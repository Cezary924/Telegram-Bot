<div align="center">
   <h1>Telegram Bot</h1>
   <h3>🤖</h3>
   <h3>Multifunctional Telegram Bot</h3>
   <a href="https://t.me/Cezary924Bot" target="__blank"><img alt="Badge with a label 'Telegram Bot' - a link takes to a chat with Cezary924Bot on Telegram" src="https://img.shields.io/badge/Telegram-Bot-222222?style=for-the-badge&logo=telegram&logoColor=30A3E6"></a>
   <a href="https://github.com/Cezary924/Telegram-Bot/actions/workflows/ci.yml" target="__blank"><img alt="A badge with a label 'CI' - a link takes to the workflow runs on GitHub" src="https://img.shields.io/github/actions/workflow/status/Cezary924/Telegram-Bot/ci.yml?style=for-the-badge&label=CI"></a><br/><br/>
   <a href="https://github.com/Cezary924/Telegram-Bot/blob/master/README.md" target="__blank"><img alt="A badge with a label 'Lang 🇬🇧' - a link takes to README file in English" src="https://img.shields.io/badge/Lang-🇬🇧-012169?style=for-the-badge"></a>
   <a href="https://github.com/Cezary924/Telegram-Bot/blob/master/README.pl-pl.md" target="__blank"><img alt="A badge with a label 'Lang 🇵🇱' - a link takes to README file in Polish" src="https://img.shields.io/badge/Lang-🇵🇱-dc143c?style=for-the-badge"></a>
</div><br/>

## ⚙️ Installation & Configuration

1. Clone this repo.
2. Install required libraries with this command:

```
pip install -r requirements.txt
```

3. Create:
    - the ```config.yaml``` file in the *config* folder and write the following code to it:
   ```
   bot_name: your_bot_name
   github_repo: your_github_repo_name
   github_username: your_github_username
   telegram_username: your_telegram_username
   telegram_id: your_telegram_id
   ```
   > Write the username without the ```@```. The person it belongs to becomes the first Administrator of the Bot, as
   > long as there is no Administrator yet. The ```telegram_id``` is optional and safer: with it the name no longer
   > decides, because a name can be taken over by somebody else.
    - the ```tokens.yaml``` file in the *config* folder and write the following code to it:
   ```
   telegram: your_telegram_token
   telegram_beta: your_another_telegram_token
   ```

4. Install [ffmpeg](https://ffmpeg.org/download.html). Services that hand out video and sound as separate files -
   YouTube among them - cannot be downloaded without it, and neither can anything sent as mp3.

5. On Linux, install the DejaVu, Liberation, Carlito and Caladea fonts as well. The preview of Word documents draws
   Times New Roman, Arial, Calibri and Cambria with the last three and everything else with DejaVu, without which it
   may not work at all. The Docker image already has both ffmpeg and the fonts.

## 🚀 Starting

1. To start the Bot, execute this command in the main directory:

```
python src/bot.py
```

> You can also add the ```beta``` argument at the end of the command shown above to use the secondary Telegram
> token.

> With Docker use ```docker compose up -d --build``` instead. The container runs as the user 1000, so on Linux give it
> its folders first: ```sudo chown -R 1000:1000 config db log tmp backup```.

2. Enjoy!

## 💾 Backups

Every Sunday at 4 in the morning the Bot packs its database, ```config.yaml``` and ```modules.yaml``` into a zip in the
*backup* folder. It keeps all of the last month and the last one of each of the eleven months before. The Administrator
can make one at any time in ```/admin```.
> The ```tokens.yaml``` file is never included, so keep the tokens somewhere else as well. Data somebody has deleted
> stays in the backups made before, until they are removed.

To restore a backup, stop the Bot, unpack the zip and put ```bot.db``` in the *db* folder and the config files in the
*config* folder.

## 🧩 Modules

Every feature is a module - a directory the Bot loads on start. Feature modules can be turned off in
```config/modules.yaml```, core modules are always there.
> Writing your own module is described in [MODULES.md](MODULES.md).

## 🧱 Core modules

- Welcome and feature list 👋 (```/start```, ```/features```)
- Help and about 💬 (```/help```, ```/about```)
- Settings, language, notifications and details about you ⚙️ (```/settings```)
- Contact and reports 📨 (```/contact```, ```/report```)
- User management and Bot control 🛠️ (```/admin```)

> ```/admin``` is a hidden command, available to the Administrator only.

## ✨ Feature modules

- Downloader of videos, music and pictures 📥 (```/downloader```)
- Assistant on a local language model 🤖 (```/llm```)
- Editing Word documents with the assistant 📝 (```/documents```)
- Reminders 🔔 (```/reminder```)
- Counters 🔢 (```/counter```)
- Sale seeker 🏷️ (```/saleseeker```)
- Body tracker ⚖️ (```/bodytracker```)
- BMI 🩺 (```/bmi```)
- Calorie calculator 🔥 (```/calories```)
- Food diary 🍽️ (```/foodtracker```)
- Drink tracker 🍺 (```/drinktracker```)
- Virtual breathalyser 🌬️ (```/breathalyser```)
- Calculator, unit converter 🧮 (```/calculator```)
- Guess Top Spotify Artist ᯤ (```/topspotifyartist```)
- Crystal ball 🔮 (```/crystalball```)
