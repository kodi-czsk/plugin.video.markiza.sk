# -*- coding: UTF-8 -*-
# /*
# *      Copyright (C) 2014 Maros Ondrasek
# *
# *
# *  This Program is free software; you can redistribute it and/or modify
# *  it under the terms of the GNU General Public License as published by
# *  the Free Software Foundation; either version 2, or (at your option)
# *  any later version.
# *
# *  This Program is distributed in the hope that it will be useful,
# *  but WITHOUT ANY WARRANTY; without even the implied warranty of
# *  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# *  GNU General Public License for more details.
# *
# *  You should have received a copy of the GNU General Public License
# *  along with this program; see the file COPYING.  If not, write to
# *  the Free Software Foundation, 675 Mass Ave, Cambridge, MA 02139, USA.
# *  http://www.gnu.org/copyleft/gpl.html
# *
# */

import gzip
import html
import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http import cookiejar

import util
from provider import ContentProvider, ResolveException


BASE_URL = 'https://www.markiza.sk/'
EMBED_URL = 'https://media.cms.markiza.sk/'
SHOWS_URL = BASE_URL + 'relacie'
TOP_URL = SHOWS_URL + '#top'
EPISODES = '/videa/cele-epizody'
BONUSES = '/videa/bonusy'
TRAILERS = '/videa/ukazky'
SEARCH_URL = BASE_URL + 'api/v1/ela/search'
SEARCH_CONTENT_ID = '136818'
SCHEDULE_URL = BASE_URL + 'api/v1/program/epg/648?day=%s'

USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0'
TIMEOUT = 15
# the schedule is only an extra information, do not wait for it too long
SCHEDULE_TIMEOUT = 5
# the web shows only 6 videos per page
WEB_PAGES = 4
# newest episodes are often available only on Voyo, how many times to look further
MAX_ROUNDS = 3

CHANNELS = [
    ('Live Markiza', '1-markiza', 'https://marhycz.github.io/picons/640/markiza.png'),
    ('Live Doma', '3-doma', 'https://marhycz.github.io/picons/640/doma.png'),
    ('Live Dajto', '2-dajto', 'https://marhycz.github.io/picons/640/dajto.png'),
    ('Live Krimi', '22-krimi',
     'https://upload.wikimedia.org/wikipedia/commons/0/0a/Logo_Mark%C3%ADza_KRIMI.png'),
    ('Live Klasik', '44-klasik', 'https://www.tv-archiv.sk/images/tv/logo/markiza-klasik.jpg'),
]


class MarkizaException(ResolveException):
    """stream.resolver reads the text from the `message` attribute"""

    def __init__(self, message):
        ResolveException.__init__(self, message)
        self.message = message


class NotFound(MarkizaException):
    pass


def _blocked(retry_after):
    when = 'neskôr'
    if retry_after and retry_after.strip().isdigit():
        when = 'o %d min' % max(1, (int(retry_after) + 59) // 60)
    return 'Markíza dočasne zablokovala prístup z vašej siete pre priveľa požiadaviek. Skúste to znova %s.' % when


def fetch(url):
    # links returned by the search contain unescaped characters
    url = urllib.parse.quote(url, safe="%/:=&?~#+!$,;'@()*[]")
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, 'Referer': BASE_URL})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        util.error('markiza.sk: %s: %s' % (url, e))
        if e.code == 429:
            raise MarkizaException(_blocked(e.headers.get('Retry-After') if e.headers else None))
        if e.code in (404, 410):
            raise NotFound('Stránka na markiza.sk neexistuje.')
        raise MarkizaException('Server markiza.sk vrátil chybu %d.' % e.code)
    except (OSError, http.client.HTTPException) as e:
        util.error('markiza.sk: %s: %s' % (url, e))
        raise MarkizaException('Nepodarilo sa spojiť s markiza.sk.')


def _attr(name, data):
    match = re.search(r'%s="([^"]*)"' % name, data)
    return html.unescape(match.group(1)).strip() if match else ''


def _seconds(text):
    """'1:02:03' -> 3723"""
    result = 0
    for part in text.split(':'):
        if not part.strip().isdigit():
            return 0
        result = result * 60 + int(part)
    return result


def _is_free(url):
    # the rest leads to voyo.markiza.sk (subscribers only)
    return url.startswith(SHOWS_URL + '/')


class markizaContentProvider(ContentProvider):

    def __init__(self, username=None, password=None, filter=None, tmp_dir='/tmp'):
        ContentProvider.__init__(self, 'markiza.sk', BASE_URL, username, password, filter, tmp_dir)
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookiejar.LWPCookieJar()))
        urllib.request.install_opener(opener)
        self.only_voyo = False

    def capabilities(self):
        return ['categories', 'resolve', 'search', '!download']

    def categories(self):
        result = [
            self.dir_item('Relácie a seriály A-Z', SHOWS_URL),
            self.dir_item('Televízne noviny', SHOWS_URL + '/televizne-noviny'),
            self.dir_item('TOP relácie', TOP_URL),
            self.dir_item('Najnovšie epizódy', BASE_URL.rstrip('/') + EPISODES),
        ]
        channels = self.channels()
        now = datetime.now().astimezone()
        schedule = self._schedule(now)
        for item in channels:
            title, plot = self._now_and_next(schedule.get(item['url'], []), now)
            if title:
                item['title'] += ':  ' + title
            if plot:
                item['plot'] = plot
        return result + channels

    def channels(self):
        """live channels without the schedule, IPTV Manager uses the titles as channel ids"""
        result = []
        for title, path, img in CHANNELS:
            item = self.video_item()
            # epg_sms.py uses the same titles
            item['title'] = title
            item['url'] = BASE_URL + 'live/' + path
            item['img'] = img
            result.append(item)
        return result

    def _schedule(self, now):
        """{channel url: programmes sorted by start}, {} if the schedule is not available

        The schedule is optional, the menu must work without it.
        """
        # The broadcast day starts between 5 and 7 am, until then the programme belongs to the previous day.
        # Use the Slovak time, not the local one (CET is enough, the summer time does not matter here).
        cet = now.astimezone(timezone(timedelta(hours=1)))
        days = [cet.date() - timedelta(days=1)] if cet.hour < 8 else []
        days.append(cet.date())
        # The timeout of urlopen applies to every IP address of the server separately,
        # only a thread which can be left behind limits the whole download.
        loaded = {}
        threads = [threading.Thread(target=self._load_schedule, args=(day, loaded), daemon=True) for day in days]
        deadline = time.monotonic() + SCHEDULE_TIMEOUT
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(max(0, deadline - time.monotonic()))
        result = {}
        for day in days:
            programmes = loaded.get(day)
            if programmes is None:
                # without the previous day the first programme of today would be offered as the next one
                util.error('markiza.sk: schedule %s is not available' % day)
                break
            if day == days[0]:
                result = programmes
            else:
                for url in result:
                    result[url] = result[url] + programmes.get(url, [])
        return result

    @staticmethod
    def _load_schedule(day, loaded):
        try:
            req = urllib.request.Request(SCHEDULE_URL % day, headers={
                'User-Agent': USER_AGENT, 'Referer': BASE_URL, 'Accept-Encoding': 'gzip'})
            with urllib.request.urlopen(req, timeout=SCHEDULE_TIMEOUT) as resp:
                data = resp.read()
                if resp.headers.get('Content-Encoding') == 'gzip':
                    data = gzip.decompress(data)
            programmes = {}
            for channel in json.loads(data.decode('utf-8'))['channels']:
                try:
                    items = [item for segment in channel['segments'] for item in segment['items']]
                    if items:
                        programmes[channel['url']] = items
                except Exception as e:
                    # one broken channel must not hide the others
                    util.error('markiza.sk: unexpected channel in schedule %s: %r' % (day, e))
            loaded[day] = programmes
        except Exception as e:
            util.error('markiza.sk: schedule %s failed: %r' % (day, e))

    @staticmethod
    def _now_and_next(programmes, now):
        """(title with times, plot) of the current programme, empty strings if unknown"""
        title = ''
        plot = []
        errors = []
        for programme in programmes:
            try:
                start, end = [datetime.fromisoformat(programme[key]).astimezone() for key in ('start_at', 'end_at')]
                name, part, description = [str(programme.get(key) or '').strip()
                                           for key in ('title', 'part', 'description')]
            except Exception as e:
                # one broken record must not hide the others
                errors.append(repr(e))
                continue
            # season or subtitle, sometimes only the same title in capitals
            if name and part and part.lower() != name.lower():
                name += part if part.startswith(':') else ' ' + part
            if start <= now < end:
                title = '%s (%s - %s)' % (name, start.strftime('%H:%M'), end.strftime('%H:%M')) if name else ''
                plot = [description]
            elif start > now:
                # a hole in the schedule would offer a programme from the next day
                if name and start - now < timedelta(hours=12):
                    plot.insert(0, 'Ďalej: %s %s' % (start.strftime('%H:%M'), name))
                break
        if errors:
            util.error('markiza.sk: %d unexpected programmes, the first one: %s' % (len(errors), errors[0]))
        return title, '\n'.join(text for text in plot if text)

    def search(self, keyword):
        keyword = keyword.strip()
        if not keyword or keyword == '#':
            return []
        return self.list_search(SEARCH_URL + '?' + urllib.parse.urlencode(
            {'query': keyword, 'offset': 0, 'contentId': SEARCH_CONTENT_ID}))

    def list(self, url):
        self.info('list %s' % url)
        if url.startswith(SEARCH_URL):
            return self.list_search(url)
        if url in (SHOWS_URL, TOP_URL):
            return self.list_shows(top=url == TOP_URL)
        if '/videa/' in url:
            return self.list_videos(url)
        return self.list_show(url)

    def list_search(self, url):
        shows, videos, more = [], [], []
        try:
            groups = json.loads(fetch(url)).get('resultGroups') or []
        except ValueError:
            raise MarkizaException('Vyhľadávanie na markiza.sk nefunguje.')
        for group in groups:
            if group.get('type') not in ('novaShow', 'novaVideo'):
                continue
            for entry in group.get('data') or []:
                data = entry.get('content') or {}
                link = data.get('link') or ''
                if not _is_free(link):
                    continue
                img = (data.get('image') or '').replace('{WIDTH}', '628').replace('{HEIGHT}', '350')
                if group['type'] == 'novaShow':
                    item = self.dir_item(data.get('title') or '', link)
                    item['img'] = img
                    shows.append(item)
                else:
                    videos.append(self._video(link, data.get('show') or '', data.get('title') or '', img,
                                              data.get('published') or '', data.get('length') or ''))
            next_page = (group.get('nextPage') or {}).get('url')
            if next_page and group['type'] == 'novaShow':
                shows.append(self.dir_item('[B]Ďalšie relácie[/B]', next_page))
            elif next_page:
                more.append(self._next(next_page))
        return shows + videos + more

    def list_shows(self, top=False):
        # top shows, currently aired shows, all shows
        blocks = fetch(SHOWS_URL).split('c-show-wrapper')[1:]
        result = []
        if not blocks:
            return result
        for tag, body in re.findall(r'<a\b([^>]*tile-asset="show"[^>]*)>(.*?)</a>', blocks[0 if top else -1], re.S):
            url = _attr('href', tag)
            if _is_free(url):
                item = self.dir_item(_attr('data-tracking-tile-show-name', tag), url)
                item['img'] = _attr('data-src', body)
                result.append(item)
        return result

    def list_show(self, url):
        url = url.rstrip('/')
        with ThreadPoolExecutor(3) as executor:
            overview = executor.submit(fetch, url + '/videa')
            # the web offers these sections even if there is nothing in them
            sections = [(title, path, asset, executor.submit(self._fetch_page, url + path)) for title, path, asset in
                        (('Bonusy', BONUSES, 'bonus'), ('Ukážky', TRAILERS, 'trailer'))]
            episodes = self.list_videos(url + EPISODES)
            page = overview.result()
            result = []
            for title, path, asset, section in sections:
                try:
                    empty = not self._show_articles(section.result(), asset, url)
                except MarkizaException:
                    # the episodes are more important
                    empty = False
                if not empty:
                    result.append(self.dir_item('[B]%s[/B]' % title, url + path))
        if not episodes:
            # some shows do not have the page with episodes
            episodes = self._show_articles(page, 'episode', url)
        self.only_voyo = not episodes and 'https://voyo.markiza.sk/' in ''.join(
            re.findall(r'<article\b[^>]*tile-asset="episode".*?</article>', page, re.S))
        return result + episodes

    @staticmethod
    def _fetch_page(url):
        try:
            return fetch(url)
        except NotFound:
            return ''

    def _show_articles(self, page, asset, show):
        return [i for i in self._articles(page, asset) if i['url'].startswith(show + '/')]

    def list_videos(self, url):
        base, _, number = url.partition('/strana-')
        number = int(number or 1)
        show = base[:base.index('/videa/')]
        asset = {BONUSES: 'bonus', TRAILERS: 'trailer'}.get(base[len(show):], 'episode')
        result, seen = [], set()
        if number > 1:
            # every page starts with the same highlighted videos
            seen.update(i['url'] for i in self._articles(self._fetch_page(base), asset))
        with ThreadPoolExecutor(WEB_PAGES) as executor:
            for _ in range(MAX_ROUNDS):
                pages = [number]
                has_next = True
                while pages and has_next:
                    urls = [base + ('/strana-%d' % i if i > 1 else '') for i in pages]
                    for page in executor.map(self._fetch_page, urls):
                        for item in self._show_articles(page, asset, show):
                            if item['url'] not in seen:
                                seen.add(item['url'])
                                result.append(item)
                        has_next = 'rel="next"' in page
                        if not has_next:
                            break
                    # most of the shows have only one page, do not ask for the others in vain
                    pages = [number + i for i in range(1, WEB_PAGES)] if pages == [number] else []
                number += WEB_PAGES
                if result or not has_next:
                    break
        if result and has_next:
            result.append(self._next('%s/strana-%d' % (base, number)))
        return result

    def _articles(self, page, asset):
        for tag, body in re.findall(r'<article\b([^>]*)>(.*?)</article>', page, re.S):
            url = _attr('href', body)
            if _attr('data-tracking-tile-asset', tag) != asset or not _is_free(url):
                continue
            date = re.search(r'class="date" datetime="(\d+)-(\d+)-(\d+)', body)
            date = '%d. %d. %d' % tuple(int(i) for i in reversed(date.groups())) if date else ''
            length = re.search(r'class="duration"[^>]*>([^<]*)<', body)
            yield self._video(url, _attr('data-tracking-tile-show-name', tag), _attr('data-tracking-tile-name', tag),
                              _attr('<img[^>]*data-src', body), date, length.group(1) if length else '')

    def _video(self, url, show, title, img, date, length):
        item = self.video_item(url, img)
        if show and show != title:
            title = '%s - %s' % (show, title)
        if date and not re.search(r'\d+\. ?\d+\. ?\d{4}', title):
            title += ' (%s)' % re.sub(r'\.(?=\d)', '. ', date)
        item['title'] = title
        if show:
            item['tvshowtitle'] = show
        if _seconds(length):
            item['duration'] = str(_seconds(length))
        return item

    def _next(self, url):
        item = self.dir_item(url=url)
        item['type'] = 'next'
        return item

    def resolve(self, item, captcha_cb=None, select_cb=None):
        item = item.copy()
        url = item['url']
        if '/live/' in url:
            embed = '%sembed/%s-live' % (EMBED_URL, url.split('-')[-1])
        else:
            page = fetch(url)
            match = re.search(r'<iframe[^>]*?src="(%s[^"]+)"' % re.escape(EMBED_URL), page[max(page.find('<main'), 0):])
            if not match:
                raise MarkizaException('Platnosť tohto videa už vypršala.')
            embed = html.unescape(match.group(1))

        data = fetch(embed)
        match = re.search(r'"src":\s*"(https?:[^"]+?\.m3u8[^"]*)"', data)
        if not match:
            error = re.search(r'class="e-title"[^>]*>(.*?)<', data, re.S)
            raise MarkizaException(html.unescape(error.group(1)).strip() if error
                                   else 'Nepodarilo sa získať adresu videa.')
        stream = self.video_item(match.group(1).replace('\\/', '/') + '|Referer=' + EMBED_URL)
        stream['title'] = item['title']
        stream['surl'] = item['title']
        return select_cb([stream]) if select_cb else [stream]
