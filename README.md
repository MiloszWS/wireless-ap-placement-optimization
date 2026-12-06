# Rozmieszczenie punktów dostępowych we Wrocławiu

Projekt studencki porównujący trzy sposoby wyboru punktów dostępowych (AP).
Każdy użytkownik musi zostać przypisany do jednego AP w zasięgu, a łączny
transfer przypisany do AP nie może przekroczyć jego przepustowości. Celem
jest minimalizacja kosztu montażu przy obsłudze wszystkich użytkowników.

## Uruchomienie

W katalogu projektu, w Pythonie 3.11 lub nowszym:

```powershell
python run.py pwr
python run.py nadodrze
python study.py
```

Bez `--plot` skrypt domyślnie porównuje trzy algorytmy na małej instancji.
Z `--plot` domyślnie pokazuje cały duży obszar: 120 użytkowników i 32 dachy.
Wykresy wymagają `python -m pip install matplotlib`; pozostałe polecenia
działają bez instalowania bibliotek.

```powershell
python run.py pwr --plot
python run.py nadodrze --plot
python run.py nadodrze --plot --distribution clustered
```

Wynikiem są odpowiednio `results/pwr.png`, `results/nadodrze.png`
i `results/nadodrze-large-clustered.png`. Rozmiar można zmienić przez
`--size small`, `--size medium` lub `--size large`. Na mapie widać
najtańsze poprawne rozwiązanie znalezione przez uruchomione metody.

## Dane z Wrocławia

- [`data/pwr.json`](data/pwr.json) — kampus PWr, od gmachu A-1 w stronę
  ulic Norwida i Janiszewskiego.
- [`data/nadodrze.json`](data/nadodrze.json) — pierzeja i kwartały wokół
  pl. św. Macieja, w rejonie ulic Henryka Brodatego, Rydygiera i Paulińskiej.

Źródło geometrii: [© OpenStreetMap contributors](https://www.openstreetmap.org/copyright),
licencja ODbL 1.0. Pliki zawierają link do mapy, datę pobrania, identyfikatory
obiektów OSM i trzy zagnieżdżone prostokąty. Współrzędne są w metrach
w układzie EPSG:2180 po odjęciu początku podanego w `origin_m`.

Kandydat na AP leży wewnątrz obrysu wybranego budynku, poza dziedzińcem
i przybliżonym pasem jezdni. W modelu montaż jest możliwy **tylko na
tak oznaczonych dachach**. Ulice są tłem mapy, nie kandydatami. Dane
są przygotowane wcześniej, więc skrypty działają offline.

## Badanie z seminarki

`study.py` zapisuje podsumowanie w `results/study.csv`: dwie lokalizacje, trzy skale
(8/16/32 dachy i 20/60/120 użytkowników), dwa rozkłady (równomierny
w prostokącie i trzy skupiska) oraz trzy stałe ziarna. Między rozkładami
zmieniają się tylko pozycje użytkowników, nie dachy ani wartości popytu.

- `exact`: enumeruje podzbiory dachów od najtańszego i dla każdego szuka
  poprawnego przypisania przez nawroty. Działa tylko w małej skali.
- `greedy`: wybiera AP obsługujący najwięcej pozostałych użytkowników
  w przeliczeniu na koszt.
- `hybrid`: zaczyna od metody zachłannej, naprawia niepełne przypisanie
  i szuka obniżki kosztu przez usuwanie lub wymianę dwóch AP na jeden.

Czas w ms obejmuje sam algorytm; zasięg obliczany jest wspólnie przed
porównaniem, a przypisanie walidowane po nim. Limit wynosi 1 s na metodę.
`timeout` może mieć koszt, jeśli algorytm zdążył znaleźć poprawne
rozwiązanie. `no_solution` heurystyki nie dowodzi niewykonalności, a
`skipped` oznacza pominięcie metody dokładnej. Różnica względem optimum
jest liczona tylko tam, gdzie dla tej samej instancji udowodniono optimum.

`results/study_details.json` zawiera szczegóły z tego samego przebiegu.
Scenariusz znajdziesz po polach `location`, `size`, `distribution` i `seed`,
a wynik w scenariuszu — po `method`.

- `users`: użytkownicy według ID, z pozycjami `x_m`, `y_m` i wymaganiami `demand_mbps`.
- `results[].assignment`: przypisanie ID użytkownika do ID obsługującego go AP.
- `results[].active_access_points`: lista użytych AP, z ID, nazwą dachu,
  identyfikatorem OSM, współrzędnymi, przepustowością, zasięgiem i kosztem każdego AP.

Współrzędne są w metrach względem `origin_m` danej lokalizacji. Jeśli metoda
nie zwróciła rozwiązania, `assignment` ma wartość `null`, a lista użytych AP
jest pusta. Przy `timeout` znalezione poprawne przypisanie jest zapisywane.

Pozycje i popyt użytkowników oraz parametry AP to dane symulowane.
Każdy dach ma jeden zestaw parametrów AP (zasięg 120 m, przepustowość
50–70 Mb/s, koszt 4–9 jednostek). Nie ma funkcji kary: koszt
podaje się tylko dla poprawnych rozwiązań. Kołowy zasięg nie uwzględnia
wysokości, ścian ani tłumienia. Obrys budynku nie potwierdza możliwości
rzeczywistego montażu na dachu.

Podstawowe testy: `python -m unittest discover -s tests`.
