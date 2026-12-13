<div align="center">
   <h1>Telegram Bot</h1>
   <h3>🤖</h3>
   <h3>Wielofunkcyjny Bot na platformie Telegram</h3>
   <a href="https://t.me/Cezary924Bot" target="__blank"><img alt="Etykieta z napisem 'Telegram Bot' - link prowadzi do czatu z Cezary924Bot na platformie Telegram" src="https://img.shields.io/badge/Telegram-Bot-222222?style=for-the-badge&logo=telegram&logoColor=30A3E6"></a>
   <a href="https://github.com/Cezary924/Telegram-Bot/actions/workflows/ci.yml" target="__blank"><img alt="Etykieta z napisem 'CI' - link prowadzi do przebiegów workflow na GitHubie" src="https://img.shields.io/github/actions/workflow/status/Cezary924/Telegram-Bot/ci.yml?style=for-the-badge&label=CI"></a><br/><br/>
   <a href="https://github.com/Cezary924/Telegram-Bot/blob/master/README.md" target="__blank"><img alt="Etykieta z napisem 'Jęz 🇬🇧' - link prowadzi do pliku README w języku angielskim" src="https://img.shields.io/badge/Jęz-🇬🇧-012169?style=for-the-badge"></a>
   <a href="https://github.com/Cezary924/Telegram-Bot/blob/master/README.pl-pl.md" target="__blank"><img alt="Etykieta z napisem 'Jęz 🇵🇱' - link prowadzi do pliku README w języku polskim" src="https://img.shields.io/badge/Jęz-🇵🇱-dc143c?style=for-the-badge"></a>
</div><br/>

## ⚙️ Instalacja i konfiguracja

1. Sklonuj to repozytorium.
2. Zainstaluj wymagane biblioteki przy pomocy tego polecenia:

```
pip install -r requirements.txt
```

3. Stwórz:
    - plik ```config.yaml``` w folderze *config* i wprowadź do niego poniższy kod:
   ```
   bot_name: nazwa_bota
   github_repo: nazwa_repo_github
   github_username: nazwa_uzytkownika_github
   telegram_username: nazwa_uzytkownika_telegram
   telegram_id: id_uzytkownika_telegram
   ```
   > Nazwę użytkownika wpisz bez ```@```. Osoba, do której należy, zostaje pierwszym Administratorem Bota, o ile żadnego
   > Administratora jeszcze nie ma. Pole ```telegram_id``` jest opcjonalne i bezpieczniejsze: gdy jest wpisane, nazwa
   > przestaje się liczyć, bo nazwę może przejąć ktoś inny.
    - plik ```tokens.yaml``` w folderze *config* i wprowadź do niego poniższy kod:
   ```
   telegram: token_telegram
   telegram_beta: inny_token_telegram
   ```

4. Zainstaluj [ffmpeg](https://ffmpeg.org/download.html). Serwisy, które oddają obraz i dźwięk w osobnych plikach - a
   takim jest YouTube - bez niego się nie pobiorą, podobnie jak nic, co ma przyjść jako mp3.

5. Na Linuksie zainstaluj też czcionki DejaVu, Liberation, Carlito i Caladea. Podgląd dokumentów Worda rysuje trzema
   ostatnimi Times New Roman, Arial, Calibri i Cambrię, a DejaVu całą resztę i bez niej może w ogóle nie działać. Obraz
   Dockera ma już i ffmpeg, i czcionki.

## 🚀 Start

1. Aby uruchomić Bota, wykonaj to polecenie będąc w głównym folderze:

```
python src/bot.py
```

> Możesz również dodać argument wywołania ```beta``` na końcu powyższej komendy, aby skorzystać z drugiego Telegram
> tokenu.

> Z Dockerem użyj zamiast tego ```docker compose up -d --build```. Kontener działa jako użytkownik 1000, więc na Linuksie
> najpierw oddaj mu jego foldery: ```sudo chown -R 1000:1000 config db log tmp backup```.

2. Gotowe!

## 💾 Kopie zapasowe

W każdą niedzielę o 4 rano Bot pakuje bazę danych, ```config.yaml``` i ```modules.yaml``` do zipa w folderze *backup*.
Trzyma wszystkie kopie z ostatniego miesiąca i po ostatniej z każdego z jedenastu wcześniejszych. Administrator może
zrobić kopię w dowolnej chwili w ```/admin```.
> Plik ```tokens.yaml``` nigdy nie trafia do kopii, więc tokeny trzymaj też gdzie indziej. Dane, które ktoś usunął,
> zostają we wcześniejszych kopiach, dopóki te nie znikną.

Aby przywrócić kopię, zatrzymaj Bota, rozpakuj zip i przenieś ```bot.db``` do folderu *db*, a pliki konfiguracji do
folderu *config*.

## 🧩 Moduły

Każda funkcja jest modułem - katalogiem, który Bot wczytuje przy starcie. Moduły funkcji da się wyłączyć w
```config/modules.yaml```, moduły rdzenia są zawsze na miejscu.
> Pisanie własnego modułu opisuje [MODULES.pl-pl.md](MODULES.pl-pl.md).

## 🧱 Moduły rdzenia

- Powitanie i lista funkcji 👋 (```/start```, ```/features```)
- Pomoc i informacje o Bocie 💬 (```/help```, ```/about```)
- Ustawienia, język, powiadomienia i dane o Tobie ⚙️ (```/settings```)
- Kontakt i zgłoszenia 📨 (```/contact```, ```/report```)
- Zarządzanie użytkownikami i Botem 🛠️ (```/admin```)

> ```/admin``` jest ukrytą komendą, dostępną wyłącznie dla Administratora.

## ✨ Moduły funkcjonalności dodatkowych

- Pobieranie filmów, muzyki i zdjęć 📥 (```/downloader```)
- Asystent na lokalnym modelu językowym 🤖 (```/llm```)
- Edycja dokumentów Worda z asystentem 📝 (```/documents```)
- Przypomnienia 🔔 (```/reminder```)
- Liczniki 🔢 (```/counter```)
- Tropiciel obniżek 🏷️ (```/saleseeker```)
- Dziennik ciała ⚖️ (```/bodytracker```)
- BMI 🩺 (```/bmi```)
- Kalkulator kalorii 🔥 (```/calories```)
- Dziennik jedzenia 🍽️ (```/foodtracker```)
- Dziennik picia 🍺 (```/drinktracker```)
- Wirtualny alkomat 🌬️ (```/breathalyser```)
- Kalkulator, konwerter jednostek 🧮 (```/calculator```)
- Zgadywanie topowego artysty Spotify ᯤ (```/topspotifyartist```)
- Magiczna kryształowa kula 🔮 (```/crystalball```)
