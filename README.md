# Navo bot

## 1. Bot ochish
Telegramda @BotFather -> /newbot -> nom: Navo -> username: masalan NavoYuklaBot (band bo'lsa boshqasini yozing). Tokenni saqlang, hech kimga bermang.

## 2. GitHub
github.com -> New repository (navo-bot, Private) -> Add file -> Upload files:
bot.py, requirements.txt, Dockerfile, README.md

## 3. Render
render.com -> New -> Web Service -> navo-bot -> Language: Docker -> Instance: Free
Environment: BOT_TOKEN = tokeningiz -> Deploy.

## 4. Uxlab qolmasligi uchun
Render bepul xizmati 15 daqiqa so'rov bo'lmasa uxlaydi. uptimerobot.com da
HTTP monitor yarating: Render bergan https://....onrender.com manzili, har 5 daqiqa.

## 5. YouTube "akkaunt talab qilyapti" desa
Alohida (asosiy bo'lmagan) Google akkauntdan cookies.txt oling va Render ->
Environment -> Secret Files ga "cookies.txt" nomi bilan qo'ying.
cookies.txt ni GitHub'ga yuklamang. Akkaunt bloklanishi ham mumkin.
