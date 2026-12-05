# Optymalizacja rozmieszczenia punktów dostępowych

`wapopt` generuje syntetycznych użytkowników i kandydatów na AP na prostokątnym
obszarze 2D. Wybiera podzbiór kandydatów o możliwie małym koszcie i przypisuje
każdego użytkownika do jednego aktywnego AP, w jego zasięgu i w granicach
przepustowości. GUI i CLI pozwalają porównywać trzy algorytmy, niezależnie
walidować rozwiązania i zapisywać eksperymenty do dalszej analizy.

## Wymagania i instalacja

Oba pakiety wymagają Pythona **3.11 lub nowszego** i pip. Backend używa NumPy,
SciPy i Matplotlib; frontend używa m.in. NiceGUI, Plotly, pandas i psutil.
Jupyter i ipywidgets są potrzebne tylko do notebooka.

W Windows PowerShell, w katalogu repozytorium:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e '.\backend[dev,notebook]'
python -m pip install -e '.\frontend[dev]'
wapopt --help
wapopt-gui --help
```

Jeśli PowerShell blokuje aktywację skryptu, sprawdź obowiązującą lokalnie
politykę wykonywania. Zamiast aktywacji można też używać bezpośrednio
`.\.venv\Scripts\python.exe` oraz `.\.venv\Scripts\wapopt.exe`.
Bez notebooka wystarczy `python -m pip install -e '.\backend[dev]'`.
Po migracji z poprzedniego układu należy ponownie zainstalować backend z
`backend\`, a następnie frontend; istniejące `data\`, `results\` i `.venv`
pozostają w katalogu głównym. Ścieżki do scenariuszy mają teraz prefiks
`backend\`.

## GUI

Z katalogu repozytorium uruchom `wapopt-gui` albo `.\run_gui.ps1` (skrypt
korzysta z repozytoryjnego `.venv`). Aplikacja nasłuchuje wyłącznie na
`127.0.0.1`, domyślnie pod `http://127.0.0.1:8080`. Jeśli port jest zajęty,
wybierz inny. Opcje można przekazać również do skryptu:

```powershell
wapopt-gui --port 8090 --workspace 'D:\wyniki_ap'
.\run_gui.ps1 --port 8090 --workspace 'D:\wyniki_ap'
```

**WAŻNE: GUI nie ma uwierzytelniania.** Użytkownicy tej maszyny, którzy mogą
połączyć się z localhost, mają dostęp do GUI i jego operacji. Uruchamiaj je
wyłącznie w zaufanym środowisku jednoosobowym; `127.0.0.1` nie izoluje
użytkowników lokalnych.

Domyślny workspace to katalog repozytorium; bez `--workspace` aplikacja może
użyć workspace zapamiętanego w ustawieniach. Jawny `--workspace` ma
pierwszeństwo. Podaj istniejący katalog z prawem zapisu, bez `..`, dowiązań
symbolicznych i punktów ponownej analizy. Workspace można też zmienić w
zakładce „Ustawienia”, gdy nie ma aktywnego zadania ani innych kart aplikacji.

Opcjonalny tryb okna natywnego wymaga pywebview:

```powershell
python -m pip install -e '.\frontend[native]'
wapopt-gui --native
```

Jego działanie zależy od środowiska; samą instalacją nie potwierdzono działania
okna natywnego.

### Praca w GUI

1. **Sieć:** wybierz Mikro 45 × 30 m, Mała 60 × 45 m, Średnia
   150 × 105 m, Duża 300 × 210 m lub własne wymiary. Ustaw stałą liczbę
   użytkowników albo zagęszczenie, rozkład równomierny lub skupiska (liczbę,
   udział, sigma i ewentualne centra) oraz zapotrzebowanie: stałe, całkowity
   lub ciągły zakres, albo profile. Propozycje profili to WWW 2, wideo HD 5
   i wideo 4K 25 Mb/s.
2. **Access pointy:** wybierz siatkę co X m, siatkę wierszy i kolumn,
   losowanie lub plik CSV. Edytuj udziały, zasięg, pojemność i koszt typów AP.
   Propozycje: Standard 18 m / 120 Mb/s / koszt 1, Wydajny
   25 m / 300 Mb/s / 2,5, Mały zasięg 10 m / 80 Mb/s / 0,6.
   Diagnoza jest szacunkowa, nie gwarantuje wykonalności.
3. **Podgląd:** ustaw lub wylosuj ziarno i generuj instancję. Mapa Plotly
   pokazuje użytkowników, kandydatów i opcjonalnie zasięgi; `check` sprawdza
   warunki konieczne. Wybierz algorytm i opcjonalny limit, aby rozwiązać
   instancję w tle; zadanie można przerwać. Wynik pokazuje m.in. przypisania,
   koszt i walidację. „Zapisz instancję” zapisuje JSON w `data\generated\`.
4. **Eksperyment:** podaj nazwę i wybierz brak sweepu lub badanie
   zagęszczenia, liczby użytkowników, rozmiaru mapy, liczby kandydatów,
   odstępu siatki, sigma albo udziału w skupiskach. Dodaj wartości lub
   wygeneruj zakres; rozmiary wpisuj jako np. `60 × 45`. Wybierz jeden lub
   oba rozkłady, 1–100 powtórzeń (domyślnie 20), ziarno początkowe
   (domyślnie 0) i co najmniej jeden z `exact`, `greedy`, `hybrid`.
   Można ustawić ich parametry zaawansowane oraz wspólny limit czasu jednego
   przebiegu; domyślnie limitu nie ma. Duży rozmiar sieci nie blokuje wyboru
   `exact`; ostrzeżenie o jego czasie jest informacyjne. Pasek podaje
   szacowane liczby instancji i przebiegów.
5. **Uruchomienie i postęp:** uruchom eksperyment, śledź przebiegi,
   czas, szacowany czas pozostały, statusy i log. „Przerwij” wymaga
   potwierdzenia; wyniki częściowe pozostają dostępne. Wybierz odpowiedni
   folder i „Wznów wybrany folder”, aby dokończyć przerwany lub zakończony
   błędem eksperyment. Wznowienie sprawdza tożsamość i środowisko opisane
   niżej. W jednym serwerze może działać tylko jedno intensywne zadanie:
   eksperyment albo rozwiązywanie podglądu.
6. **Wyniki:** przejrzyj historię, także wyniki częściowe, kafelki, wykresy
   Plotly i filtrowaną tabelę. Kliknięcie wiersza pokazuje mapę i porównanie
   metod dla instancji. Można pobrać CSV, otworzyć folder i wygenerować
   wykresy PNG. Koszt i gap porównują wspólny podzbiór poprawnych wyników;
   niepowodzenia pokazano osobno, a timeout nie jest czasem ukończenia.

Zakładka **Ustawienia** zawiera workspace, tryb jasny/ciemny, domyślne
powtórzenia i limit dla nowych formularzy oraz informację o porcie.
Port zmienia się przy ponownym uruchomieniu przez `--port`.

Stan formularza jest wspólny dla danego workspace i istnieje tylko w pamięci
serwera: przeżywa odświeżenie strony, ale nie restart aplikacji. Projekt
świadomie zastąpił plikową pamięć sesji NiceGUI, która mogła nadpisać cel
dowiązania twardego. Aby zachować parametry, użyj „Zapisz ustawienia…” i
„Wczytaj ustawienia…”; zapis to JSON eksperymentu z osadzonym scenariuszem.
Import przyjmuje JSON scenariusza lub eksperymentu, ale może jawnie odrzucić
nieobsługiwane pola, względną ścieżkę do scenariusza bazowego lub wiele
scenariuszy bazowych. Ścieżki do plików używanych przez GUI muszą wskazywać
pliki we workspace; przesyłane JSON i CSV mają limit 1 MB.

### Workspace i przerwane zadania

Ścieżki poniżej są względne wobec workspace, nie katalogu `backend`:

* `data\generated\` – zapisane instancje podglądu;
* `data\imports\` – przesłane pliki kandydatów CSV;
* `data\settings\` – zapisane parametry formularza w JSON;
* `data\gui_jobs\`, `data\gui_storage\`, `data\gui_temp\`, `data\gui_mpl\`
  – pliki robocze GUI;
* `frontend_settings.json` – ustawienia aplikacji, w tym wybór workspace;
* `results\<nazwa>\<timestamp-...>\` – konfiguracja, status, instancje,
  przebiegi, podsumowania i opcjonalne wykresy eksperymentu.

Przebiegi i podsumowania są zapisywane przyrostowo, więc można przeglądać
wyniki podczas pracy i po przerwaniu. Po restarcie serwera GUI oznacza jako
`cancelled` tylko zadania, których zakończenie potwierdzono na podstawie
tożsamości procesu. Stary `running` bez tożsamości lub stan niepewny może
zablokować start i wznowienie; wymaga ręcznej kontroli procesu i artefaktów.
Nie zakładaj, że taki proces już nie działa. Starsze lub uszkodzone wyniki
traktuj jako tylko do odczytu: GUI może odmówić ich usunięcia lub wznowienia;
nie nadpisuj ich, aby wymusić operację.

## Szybki start: generowanie i rozwiązanie

Polecenia poniżej uruchamiaj z katalogu repozytorium. Generują małą instancję
micro, sprawdzają warunki konieczne i uruchamiają hybrydę:

```powershell
wapopt generate --config backend\configs\scenarios\micro_uniform.json --seed 7 --set users.count.density_per_100m2=0.5 --out results\demo\instance.json
wapopt check --instance results\demo\instance.json
wapopt solve --instance results\demo\instance.json --algorithm hybrid --time-limit 5 --param max_iterations=30 --out results\demo\hybrid.json
```

`generate` wypisuje identyfikator instancji; `check` wypisuje `n`, `m` oraz
wynik wstępnego sprawdzenia. Jeśli wynik zawiera poprawne rozwiązanie, można
je ponownie sprawdzić i narysować:

```powershell
wapopt validate --instance results\demo\instance.json --solution results\demo\hybrid.json
wapopt plot --instance results\demo\instance.json --solution results\demo\hybrid.json --out results\demo\map.png
```

Plik wyniku bez rozwiązania nie nadaje się do wykresu rozwiązania; samą
instancję można narysować, pomijając `--solution`. Te same zapisane dane
wejściowe można porównać innymi metodami, np.:

```powershell
wapopt solve --instance results\demo\instance.json --algorithm exact --time-limit 5 --out results\demo\exact.json
wapopt solve --instance results\demo\instance.json --algorithm greedy --time-limit 5 --param criterion=demand --out results\demo\greedy.json
```

`wapopt --help` i `wapopt <komenda> --help` opisują opcje. Siedem komend to
`generate`, `check`, `solve`, `validate`, `plot`, `experiment` i `summarize`.
Kod wyjścia `0` nie oznacza, że solver znalazł rozwiązanie: `solve` zwraca `1`
dla statusu `error`, a `validate` dla niepoprawnego rozwiązania. Błędy danych
zwracają `1`, błędne użycie CLI `2`; `--debug` pokazuje traceback.

## Konfiguracja

Osiem scenariuszy w `backend\configs\scenarios` obejmuje `micro`, `small`, `medium`
i `large`, każdy w wariancie `uniform` i `clustered`. Domyślnie:

| Rozmiar | Obszar (m) | Kandydaci | Użytkownicy |
|---|---:|---:|---:|
| micro | 45 × 30 | 6 | 16 |
| small | 60 × 45 | 12 | 32 |
| medium | 150 × 105 | 70 | 189 |
| large | 300 × 210 | 280 | 756 |

Przykłady używają zagęszczenia 1,2 osoby/100 m², siatki 15 m, promienia
18 m, pojemności 120 Mb/s, kosztu 1 i żądań całkowitych 3–8 Mb/s. Parametry
są umowne, a wykonalność nie jest gwarantowana.

JSON scenariusza określa `scenario`, `seed`, wymiary `area`, `users` i
`candidates`. Liczba użytkowników może być stała (`users.count.mode: fixed`,
`n`) lub wynikać z zagęszczenia (`density`, `density_per_100m2`).
Rozmieszczenie jest równomierne przy stałej liczbie punktów, nie jest procesem
Poissona, albo skupiskowe (`clustered`, m.in. `cluster_count`, `cluster_share`,
`sigma_m`). Zapotrzebowanie `demand_mbps` obsługuje `constant`, `uniform_int`,
`uniform` i `choice`. Kandydaci pochodzą z siatki (`spacing_m` albo `rows`
i `cols`), losowania (`count`, opcjonalnie odstęp od krawędzi i między
punktami) lub CSV (`placement.mode: file`, `path`). CSV wymaga kolumn
`id,x_m,y_m`; opcjonalne `radius_m,capacity_mbps,cost,type` podają parametry
w wierszu, a brakujące wartości pochodzą z konfiguracji. Względną ścieżkę CSV
rozstrzyga katalog pliku scenariusza. Wspólne `radius_m`, `capacity_mbps`, `cost` można zastąpić
listą `types` z nazwą, udziałem i parametrami każdego typu.

`--set ścieżka=JSON` można podać wielokrotnie. Liczby nie wymagają cudzysłowów,
ale tekst JSON musi je zachować. W Windows PowerShell poniższy przykład używa
`--%` i `\"`, aby cudzysłowy dotarły do programu jako część wartości JSON:

```powershell
wapopt --% generate --config backend\configs\scenarios\micro_uniform.json --seed 7 --set users.distribution.mode=\"clustered\" --out results\demo\clustered.json
```

Po `--%` PowerShell nie rozwija zmiennych ani nie interpretuje dalszej części
wiersza w zwykły sposób. Przełączając tryb, trzeba podać wymagane pola nowego
trybu. Konfiguracja jest walidowana; nieznane klucze i niepoprawne wartości
powodują błąd ze ścieżką pola.

## Algorytmy, wyniki i statusy

* `exact` przeszukuje podzbiory z odcinaniem według kosztu i dokładnie sprawdza
  przypisanie. Domyślnie nie wymusza limitu liczby kandydatów; opcjonalny
  `--param max_candidates=20` jawnie go ustawia. Koszt jest wykładniczy:
  do `2^m` podzbiorów oraz sprawdzanie przypisania. Podzbiory generowane są
  leniwie, ale duże zadania nadal mogą trwać bardzo długo; ustaw limit czasu
  lub przerwij zadanie w GUI.
* `greedy` wybiera AP według liczby użytkowników na jednostkę kosztu;
  `--param criterion=demand` wybiera zamiast tego sumę żądań.
* `hybrid` zaczyna od zachłannego rozwiązania lub próby naprawy, a następnie
  próbuje tańszych ruchów usunięcia i wymiany dwóch AP na jeden. Parametry
  obejmują `max_iterations`, `max_pair_moves` i `node_limit`.

`solve` zapisuje JSON z parametrami, statusem, czasem `runtime_s`, rozwiązaniem
lub `null`, kosztem, statystykami i raportem niezależnego walidatora.
Walidator sprawdza m.in. przypisania, zasięg i obciążenie AP.

| Status | Znaczenie |
|---|---|
| `optimal` | Udowodnione optimum metody dokładnej. |
| `feasible` | Poprawne rozwiązanie, bez dowodu optymalności. |
| `no_solution` | Nie znaleziono rozwiązania; nie dowodzi to niewykonalności. |
| `infeasible` | Stwierdzono niewykonalność w dokładnym przeszukaniu. |
| `timeout` | Osiągnięto limit czasu; wynik może zawierać poprawne rozwiązanie, ale nie dowód optimum. |
| `error` | Błąd przebiegu, np. przekroczony `max_candidates`. |

W `check` status `infeasible` oznacza naruszenie warunku koniecznego;
`unknown` oznacza tylko, że sprawdzenie nie wykazało niewykonalności.
Spełnienie tych warunków nie dowodzi istnienia przypisania. Limity
`node_limit` mogą pozostawić dokładne sprawdzenie nierozstrzygnięte.
Czas algorytmu obejmuje obliczanie zasięgu, ale nie generowanie instancji,
zapis czy wykresy. Limit czasu jest kooperacyjny: blok obliczeń, alokacja lub
końcowa walidacja mogą zakończyć się po terminie.

## Eksperymenty

`backend\configs\experiments\baseline.json` porównuje trzy metody na micro,
`scale.json` porównuje heurystyki na small/medium/large, a `density.json`
zmienia zagęszczenie i rozkład na medium. Każdy gotowy plik ma **20 ziaren**.
Najpierw warto uruchomić pilotaż na 2–3 ziarnach i dobrać limity czasu;
pełne przebiegi, zwłaszcza dla dużych instancji, mogą trwać długo.

Przykład tworzy kopię konfiguracji baseline z dwoma ziarnami, bez BOM
(ważne w Windows PowerShell 5.1), uruchamia ją, wznawia i tworzy wykresy:

```powershell
New-Item -ItemType Directory -Force results | Out-Null
$pilot = Get-Content backend\configs\experiments\baseline.json -Raw | ConvertFrom-Json
$pilot.base_scenarios = @($pilot.base_scenarios | ForEach-Object { (Resolve-Path (Join-Path 'backend' $_)).Path })
$pilot.name = 'baseline_pilot'
$pilot.seeds.count = 2
$pilotPath = Join-Path (Get-Location).Path 'results\baseline-pilot.json'
[System.IO.File]::WriteAllText($pilotPath, ($pilot | ConvertTo-Json -Depth 20), [System.Text.UTF8Encoding]::new($false))
$summary = wapopt experiment --config $pilotPath --out results
$summary
$runDir = Split-Path $summary -Parent
wapopt experiment --config $pilotPath --out results --resume
wapopt summarize --results $runDir
```

`experiment` wypisuje ścieżkę `summary.csv`. Po udanym uruchomieniu `summarize`
domyślnie zapisuje wykresy w podkatalogu `plots`; `--out` wybiera inny katalog.
Analogicznie można skopiować `scale.json` i `density.json` do pilotażu lub
uruchomić oryginalny plik dla pełnych 20 ziaren:

```powershell
wapopt experiment --config backend\configs\experiments\baseline.json --out results
```

Iloczyn wartości `sweep`, scenariuszy bazowych i ziaren tworzy instancje;
algorytmy działają kolejno na tych samych zapisanych instancjach. Katalog
`results\<name>\<timestamp-...>` zawiera `instances\`, `runs\`, `experiment.json`,
`environment.json`, `manifest.json`, `conditions.json`, `status.json`, `summary.csv` i
`summary_spreadsheet.csv`.
CSV ma wiersz na przebieg, m.in. status, poprawność, koszt, czas i `gap_pct`.
Wartości sweep są dostępne w kolumnach `sweep_<klucz>`; obiekt `area`
z oboma wymiarami ma postać np. `60x45`. `base_scenario` może być pełnym
obiektem scenariusza; jego względne ścieżki plików są względem katalogu
konfiguracji eksperymentu. Obiekt w sweep jest głęboko scalany.
`time_limit_s` jest wspólny dla wszystkich algorytmów; `null` oznacza brak limitu.
Sprzeczne indywidualne limity są odrzucane.
Gap jest obliczany tylko dla poprawnego wyniku i dodatniego optimum
potwierdzonego przez `exact` dla tej instancji. Wykresy kosztu i gapu
porównują wspólny podzbiór instancji poprawnych dla wszystkich metod;
niepowodzenia pokazują osobno. Warunki serii rozróżniają rozkłady, scenariusze,
inne ustawienia sweep i konfiguracje bazowe; dla kandydatów z pliku także
SHA-256 zawartości CSV zapisany w `conditions.json`. Starsze wyniki z
instancjami korzystającymi z pliku, ale bez tej informacji, nie mogą być
wiarygodnie grupowane i wykres zgłasza błąd. Dla samodzielnego starszego CSV
bez metadanych instancji można rozróżnić tylko warunki dostępne w CSV
(źródło oznaczone jako nieznane).

`--resume` szuka pasującego katalogu i ponownie używa zweryfikowanych artefaktów;
gdy brak dopasowania, tworzy nowy katalog. Tożsamość obejmuje eksperyment,
wejścia, hash kodu pakietu, wersję i build Pythona, platformę, wersje
zainstalowanych dystrybucji oraz istotne ustawienia wątków i haszowania.
Zmiana plików kodu po załadowaniu pakietu wymaga ponownego uruchomienia
procesu. Hash obejmuje pliki źródłowe, a nie gwarantuje zgodności wykonywanego
kodu z nimi: standardowy import Pythona może użyć nieaktualnego bytecode
(np. po zmianie źródła z zachowaniem rozmiaru i czasu modyfikacji), a zmiany
w pamięci nie są wykrywane. W razie wątpliwości usuń katalogi `__pycache__`
pakietu i uruchom proces ponownie; jeśli poprzednie wyniki mogły powstać
z nieaktualnego bytecode, rozpocznij nowy eksperyment bez `--resume`.
Starsze katalogi bez obecnej tożsamości nie są wznawiane.
Wyjątek algorytmu jest zapisywany jako zweryfikowany wynik `error` z komunikatem
i tracebackiem oraz logowany; pozostałe metody nadal działają. `--debug`
dołącza traceback do komunikatu logu.
Uszkodzone istniejące artefakty są zgłaszane, nie usuwane; tymczasowe pliki
po przerwanym zapisie atomowym są ignorowane. Zmiany sprzętu lub bibliotek
natywnych niewidoczne w tych metadanych nie są wykrywane.

`--resume-dir <katalog>` wznawia konkretny katalog i zgłasza błąd, jeśli jego
tożsamość lub środowisko nie pasuje. `--progress jsonl` emituje wyłącznie
zdarzenia JSONL na stdout: `started`, `instance_generated`, `run_started`,
`run_finished`, `finished` lub `failed`; pominięty przebieg ma `skipped: true`.
`status.json` zawiera `status`, `completed_runs`, `total_runs`, `started_at`
i `finished_at`; anulowanie oznacza frontend. Wyniki JSON i CSV są dostępne
przyrostowo, a przy wznowieniu CSV jest naprawiany na podstawie zweryfikowanych
plików przebiegów.

**Bezpieczeństwo CSV:** `summary.csv` zachowuje surowe wartości do
przetwarzania i może zawierać tekst interpretowany przez arkusz jako formuły;
nie otwieraj bezpośrednio niezaufanego surowego CSV w Excelu. W GUI wybierz
„Pobierz CSV bezpieczny dla arkusza”, nie „Pobierz surowy CSV”.
`summary_spreadsheet.csv` poprzedza ryzykowne komórki tekstowe apostrofem.
W eksporcie backendu wartości liczbowe pozostają liczbowe; GUI odczytuje CSV
jako tekst i może też poprzedzić apostrofem wartość zaczynającą się od `+`
lub `-`.
Arkusz może zmienić zabezpieczenia przy ponownym zapisie; ponownie
wyeksportowane pliki należy traktować jako niezaufane.
W Excelu użyj Dane → Z pliku tekstowego/CSV, wybierając UTF-8 i przecinek
jako separator; do arkusza wybierz `summary_spreadsheet.csv`.

## Powtarzalność i zachowanie liczbowe

Generator używa nazwanych, niezależnych strumieni NumPy dla centrów, pozycji
i żądań użytkowników oraz pozycji i typów kandydatów. Ta sama konfiguracja
i ziarno w tym samym środowisku odtwarzają dane instancji i jej identyfikator.
`metadata.created_at` zapisuje faktyczny czas tworzenia i może się różnić;
nie jest częścią hasha identyfikatora. Czasy przebiegów także mogą się różnić.
Podstawą porównań jest zapisana instancja, nie samo ziarno.

Porównania ograniczeń i kosztów używają dokładnej arytmetyki całkowitej dla
podanych wartości: liczby całkowite pozostają całkowite, a float oznacza swoją
dokładną wartość binary64. Bezwzględna tolerancja `1e-9` jest stosowana raz
na pojemność każdego AP oraz do każdego promienia zasięgu. Zasięg obliczany
jest w ograniczonych blokach wektorowych z dokładnym sprawdzeniem przy
granicach numerycznych; walidator sprawdza go niezależnie.

Wyniki zachowują API liczb JSON: całkowite sumy są raportowane dokładnie,
również powyżej zakresu dokładnych liczb binary64; niecałkowite są zaokrąglane
do binary64 albo do liczby całkowitej, gdy są zbyt duże dla binary64.
Porównania nie używają tych zaokrąglonych raportów. Czytniki odrzucają liczby
całkowite geometrii, żądań, pojemności i kosztów zbyt duże do konwersji na
skończone binary64; nie wprowadzono nowego limitu `2**53`.

## Testy i notebook

Po instalacji z `[dev]` uruchamiaj testy i lint osobno dla obu pakietów.
Z katalogu repozytorium w PowerShell:

```powershell
Push-Location backend
ruff check .
pytest
pytest --cov=wapopt.config --cov=wapopt.generator --cov=wapopt.generators --cov=wapopt.validation --cov=wapopt.assignment --cov=wapopt.algorithms --cov-report=term-missing
Pop-Location

Push-Location frontend
ruff check .
pytest
Pop-Location
```

Polecenie `pytest --cov=...` raportuje pokrycie wskazanych modułów; docelowo każdy
z obszarów konfiguracji, generatorów, walidacji, przypisania i algorytmów
powinien mieć co najmniej 85%.

Po instalacji z `[notebook]` uruchom z katalogu repozytorium:

```powershell
jupyter notebook backend\notebooks\explorer.ipynb
```

Notebook udostępnia kontrolki generowania, rozwiązywania i zapisu instancji
oraz przykład analizy podsumowania. Jupyter i ipywidgets nie są wymagane
do CLI ani biblioteki.

## Architektura i ograniczenia

`backend\src\wapopt\config.py` waliduje konfigurację, `generator.py` i `generators\`
tworzą instancję, `instance.py` ją zapisuje, `algorithms\` i `assignment.py`
rozwiązują problem, a `validation.py` niezależnie sprawdza rozwiązania.
`experiments.py`, `plotting.py` i `cli.py` obsługują serie, wykresy i interfejs.
`backend\configs\` zawiera wejścia, `backend\notebooks\` eksplorator, a
`backend\tests\` testy. Generator, solver i walidator komunikują się przez
wspólny format instancji.

`frontend\src\wapopt_gui\app.py` uruchamia lokalny serwer NiceGUI;
`wizard.py`, `experiment_screen.py`, `results_screen.py` i `settings_screen.py`
tworzą ekrany. `state\` przechowuje modele i przeliczenia formularzy,
`services\backend_api.py` udostępnia funkcje backendu, a
`services\job_runner.py` uruchamia zadania w osobnym procesie i odbiera
postęp JSONL. `services\results_repository.py` czyta wyniki i ogranicza
operacje na ścieżkach. `frontend\tests\` zawiera testy frontendu. Backend
pozostaje samodzielny i nie wymaga GUI.

Model używa odległości euklidesowej i kołowego zasięgu. Nie uwzględnia
przeszkód, ścian, pięter, tłumienia, kanałów, interferencji, mocy sygnału
ani przemieszczania użytkowników. `capacity_mbps` to uproszczona dostępna
przepustowość, nie nominalna szybkość Wi-Fi; nie zależy od odległości ani
liczby użytkowników. Kandydat jest hipotetycznym miejscem instalacji, a nie
istniejącym AP. Parametry przykładów są założeniami symulacji, nie pomiarami.
Projekt nie korzysta z rzeczywistych map ani danych GIS; nie jest modelem
propagacji radiowej ani aplikacją wdrożeniową.
