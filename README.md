# plugin.video.markiza.sk

Kodi video doplnok pre [markiza.sk](https://www.markiza.sk). Postavený na
frameworku `script.module.stream.resolver`.

## Funkcie

- živé vysielanie: Markíza, Doma, Dajto, Krimi, Klasik (s práve vysielanou
  a ďalšou reláciou)
- archív relácií a seriálov A-Z, TOP relácie, najnovšie epizódy
- celé epizódy, bonusy a ukážky v samostatných zoznamoch
- vyhľadávanie relácií a videí
- zoznam kanálov a TV program (EPG) pre IPTV Manager

## Obmedzenia

- Videá, ktoré sú dostupné len na Voyo, sa nezobrazujú. Ak sú na Voyo všetky
  celé epizódy relácie, doplnok na to upozorní.
- Markíza na webe neponúka titulky ani audiokomentár.
- Pri priveľkom počte požiadaviek markiza.sk dočasne zablokuje prístup z danej
  siete. Doplnok zobrazí, kedy to skúsiť znova.

## Inštalácia

Doplnok je v repozitári [xbmc-kodi-cz](https://github.com/xbmc-kodi-cz).
Ručná inštalácia:

1. Skopírujte priečinok `plugin.video.markiza.sk` do Kodi priečinka s doplnkami
   (`~/.kodi/addons/` alebo ekvivalent na danej platforme).
2. Uistite sa, že je nainštalovaný `script.module.stream.resolver`.
3. Reštartujte Kodi a doplnok povoľte.

## Nastavenia

| Nastavenie | Popis |
|---|---|
| Počet dní EPG | koľko dní TV programu sa načíta pre IPTV Manager |

## Zmeny

Pozri [changelog.txt](changelog.txt).

## Licencia

Pozri [LICENSE.txt](LICENSE.txt).
