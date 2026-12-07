<div align="center">

<img src="friday/ui/static/favicon.svg" width="88" height="88" alt="Логотип Пятница">

# Пятница (Friday)

**Локальный голосовой ИИ-ассистент для Windows, который не мешает работать и играть.**  
Плавающий Dynamic Island HUD, фоновые мосты к браузеру и программам без кражи курсора,  
офлайн Fast Router `< 10 мс`, локальная память Recall FTS5, обходы блокировок и шифрованный сейф DPAPI.

[![OS](https://img.shields.io/badge/Windows-10%20%2F%2011-0078D6?style=flat-square&logo=windows)](https://github.com/Kosiposhaaa/friday/releases)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![Release](https://img.shields.io/badge/Версия-0.5.0--beta-8b5cf6?style=flat-square)](https://github.com/Kosiposhaaa/friday/releases)
[![License](https://img.shields.io/badge/Лицензия-MIT-22c55e?style=flat-square)](LICENSE)

[**Скачать установщик (.exe)**](#быстрая-установка) · [**Скриншоты**](#интерфейс) · [**Обходы (Proxy / VPN / DNS)**](#сеть-обходы-блокировок-и-звонки-в-telegram) · [**Подробная настройка (SETUP.md)**](docs/SETUP.md)

</div>

---

## Интерфейс

<div align="center">
  <img src="docs/screenshots/chat.png" alt="Пятница — Главный экран чата и рабочего пространства" width="100%">
  <p><sub><b>Чат и рабочее пространство</b> — быстрые команды (&lt; 10 мс), локальный поиск Recall и подтверждение опасных действий</sub></p>
</div>

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/brain.png" alt="Интеллект, провайдеры ИИ и обходы сети">
      <br><sub><b>Интеллект и сеть</b> — гибрид моделей + настройка Proxy / VPN / SmartDNS</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/voice.png" alt="Голосовой стек, TTS и отпечаток голоса">
      <br><sub><b>Голос и звук</b> — GigaAM-v4, Voiceprint, Edge / Fish / Gemini TTS</sub>
    </td>
  </tr>
  <tr>
    <td colspan="2" align="center">
      <img src="docs/screenshots/apps.png" alt="ПК, музыка, почта, MCP и плагины" width="55%">
      <br><sub><b>ПК и сервисы</b> — музыка везде, IMAP/Google, MCP-серверы и сейвы окон</sub>
    </td>
  </tr>
</table>

---

## Чем Пятница отличается от обычных ассистентов

Большинство десктопных ИИ-утилит либо представляют собой простое окно чата, куда всё приходится копировать вручную, либо медленно кликают по скриншотам, воруя курсор и сворачивая игры. Пятница сначала работает через **нативные фоновые мосты** и держит всё под контролем без лишнего шума.

| Возможность | Обычный AI-ассистент | Пятница (Friday) |
|---|---|---|
| **Скорость базовых команд** | 2–5 сек ожидания облачной LLM | **< 10 мс офлайн Fast Router** (0 токенов на запуск программ, громкость, музыку, таймеры, папки) |
| **Мышка и фокус окон** | Ворует курсор, сворачивает игры | **Фоновые мосты** (WebSocket к браузеру, Spicetify, Windows SMTC, MTProto, Explorer COM) |
| **Память экрана (Recall)** | Тяжёлые скриншоты или отправка в облако | **100% локальный SQLite FTS5** (0 скриншотов, пауза в играх и кино, фильтр банков/инкогнито) |
| **Интерфейс статуса** | Спрятан в трее или мешает окнами | **Dynamic Island HUD** (стеклянная пилюля с эквалайзером, прогрессом и кнопками `[Да]/[Нет]`) |
| **Безопасность** | Пароли в открытом тексте | **Voiceprint + шифрованный сейф DPAPI + Confirm Gate** перед отправкой сообщений и опасными командами |
| **Обходы для РФ/СНГ** | Сломано без системного VPN | **Встроенный выбор:** Proxy (пресеты v2rayN / Clash / Hiddify / Sing-box), SmartDNS, VPN, VPS-релей |

---

## Ключевые возможности

- **Dynamic Island HUD и нативное окно управления:** полупрозрачная пилюля поверх окон + тёмная панель (`http://127.0.0.1:18766`) на WebView2 (`friday-settings.exe`).
- **Офлайн Fast Router (< 10 мс, 0 токенов):** мгновенно открывает сайты и программы, регулирует громкость отдельных приложений, управляет музыкой (Spotify, Яндекс Музыка, YouTube Music, SoundCloud, VK, AIMP), яркостью/Wi-Fi/Bluetooth, буфером обмена и таймерами.
- **Локальный Recall (`data/recall.db`):** помнит сайты, карточки товаров, папки и окна, с которыми вы работали. Можно спросить: *«Помнишь, я вчера смотрел механическую клавиатуру на Ozon? Открой»* — и полистать варианты командой *«не то, следующая»*.
- **Браузерный мост (`browser_extension/`):** Chrome / Brave через WebSocket (`ws://127.0.0.1:18765`) — работа со вкладками, DOM и `<iframe>`, автозаполнение форм, управление видеоплеерами на сайтах, фоновый поиск.
- **Мультипровайдерный «Мозг» и Гибрид:** комбинируйте **Google Gemini**, **Groq LPU**, **Z.ai GLM-4.5-Flash** (работает в РФ без карты), **DeepSeek**, **OpenRouter** или локальные **Ollama / LM Studio** с авто-ротацией пула ключей.
- **Голос и отпечаток голоса:** локальное распознавание **GigaAM-v4**, **Deepgram Nova-3**, **Gemini Live**, **Groq Whisper**, озвучка **Edge TTS / Fish Audio / Gemini TTS** и защита **Voiceprint** от чужих голосов и YouTube.
- **Telegram (AyuGram / MTProto, бот и звонки):** чтение непрочитанных, черновики, VIP-уведомления, автоответчик, удалённое управление ПК через Telegram-бота и **голосовые P2P-звонки**.
- **Сейф паролей DPAPI, почта IMAP, Google Workspace, MCP и плагины:** все пароли зашифрованы под учёткой Windows (`CryptProtectData`) и подставляются в формы вслепую, без показа секрета нейросети.

---

## Быстрая установка

### Способ 1. Готовый установщик для Windows (`FridaySetup.exe`) — рекомендуется

Подходит для большинства пользователей: Python и зависимости уже упакованы, офлайн-модели голоса включены.

1. Скачайте **`FridaySetup.exe`** со страницы [**Releases**](https://github.com/Kosiposhaaa/friday/releases).
2. Запустите установщик и следуйте шагам (по умолчанию ставится в `%LOCALAPPDATA%\Friday`).
3. После запуска откроется **Мастер настройки**: выберите способ подключения к сети, вставьте хотя бы один ключ ИИ (например, бесплатный Gemini или Z.ai) — и всё готово к работе.

### Способ 2. Установка из исходников (для разработчиков)

Рекомендуется **Python 3.11** (под него зафиксирован точный список версий в `requirements.lock`).

```powershell
git clone https://github.com/Kosiposhaaa/friday.git
cd friday
.\install.bat
```

`install.bat` сам создаст `.venv`, установит зависимости из `requirements.lock` (с фолбэком на `requirements.txt`), скопирует `.env.example` в `.env` и проверит систему (`--selftest`). Для облегчённой установки только ядра: `.\install.bat --core`.

Запуск после установки:
```powershell
.\launch_friday.pyw
```
*(Либо через батники `.\scripts\start_friday.bat` с консолью и `.\scripts\start_friday_tray.bat` в трей.)*

> [!NOTE]
> Полная пошаговая инструкция (включая установку расширений браузера/Spicetify, нюансы с моделью Vosk и настройку локальной Ollama) — в **[docs/SETUP.md](docs/SETUP.md)**.

---

## Сеть, обходы блокировок и звонки в Telegram

Чтобы не включать VPN на весь компьютер (чтобы не тормозили игры и загрузка файлов), в Пятнице прямо в интерфейсе встроены несколько режимов обхода:

| Режим | Как работает | Что открывает | Комментарий |
|---|---|---|---|
| **Proxy (`proxy`)** ⭐ | Локальный SOCKS5/HTTP прокси (`v2rayN :10808`, `Clash :7890`, `Hiddify :12334`, `Sing-box :1080`) | **Все нейросети** (Gemini, **Groq**, OpenRouter, Deepgram), TTS и чаты Telegram | **Лучший выбор.** Локальные Ollama/LM Studio и LAN автоматически идут напрямую без прокси |
| **VPN (`auto`)** | Автоматически использует активный системный VPN (TUN) на ПК | **Абсолютно всё**, включая **звонки в Telegram** | Удобно, если системный VPN у вас включён постоянно |
| **SmartDNS (`smartdns`)** | Встроенный DoH/DoT-резолвер только для доменов ИИ внутри Пятницы | Gemini, OpenRouter, Deepgram, Edge TTS, Fish Audio | Не требует VPN/прокси, но **Groq через SmartDNS НЕ работает** (блок по IP `403`) |
| **Direct (`direct`)** | Прямое соединение без обходов | **Z.ai (GLM-4.5-Flash)**, DeepSeek, локальные **Ollama / LM Studio** | Для локальных моделей и сервисов, доступных напрямую |

> [!WARNING]
> **Про Groq:** API Groq проверяет IP-адрес и возвращает `403` в РФ. Через **SmartDNS** он **не работает** — для Groq нужен **Proxy** (рекомендуется) или **VPN**.

> [!IMPORTANT]
> **Важно про звонки в Telegram:**  
> Обычные сообщения, черновики и Telegram-бот отлично работают через прокси (`socks5://` или `tg-ws-proxy`).  
> Но **голосовые P2P-звонки в Telegram используют UDP-трафик (WebRTC)** и через обычный HTTP/SOCKS5-прокси работать **не будут**. Для звонков в РФ используйте либо:
> 1. Системный **VPN (TUN)** с поддержкой UDP;
> 2. Либо встроенный лёгкий **VPS-релей** из папки **[vps_call_relay/](vps_call_relay/README.md)** (~50–70 МБ ОЗУ на любом минимальном зарубежном VPS — VPN на вашем ПК при этом не нужен!).

Подробный разбор всех настроек обхода, прокси для Telegram и запуска VPS-релея — в **[docs/SETUP.md](docs/SETUP.md)**.

---

## Горячие клавиши

- **`Alt + V`** — голосовой запрос в любом окне (не сбивает фокус);
- **`Alt + J`** или **`Shift + Alt + X`** — быстрая голосовая диктовка текста в активное поле ввода;
- **`Alt + S`** — выделить область экрана и задать вопрос по фрагменту;
- **Голосовая активация** — «Пятница, ...» / «Friday, ...».

---

## Структура проекта

```text
friday/
├── friday/
│   ├── core/            # Ядро агента, гибридный LLM-роутер, Fast Router, Recall, Vault DPAPI, субагенты
│   ├── voice/           # Захват микрофона, WASAPI AEC, Wake Word, Voiceprint, GigaAM/Deepgram/Whisper, TTS
│   ├── tools/           # Мосты: браузер, Win32/UIA, Explorer, AyuGram MTProto, музыка, почта, MCP
│   ├── ui/              # Dynamic Island HUD, трей, веб-панель (127.0.0.1:18766), фронтенд
│   └── i18n/            # Словари ru.json / en.json
├── browser_extension/   # Расширение Manifest V3 для Chrome / Brave (DOM, формы, видеоплееры)
├── spicetify_extension/ # Фоновый мост для Spotify (треки, лайки, управление)
├── desktop_app/         # Нативная обёртка окна панели на Rust (WebView2)
├── vps_call_relay/      # Отдельный лёгкий VPS-релей для голосовых звонков в Telegram без VPN на ПК
├── docs/                # Подробный гайд (SETUP.md), документация плагинов (PLUGIN_SDK.md), скриншоты
├── scripts/             # Скрипты запуска и сборки установщика (PyInstaller + Inno Setup)
└── tests/               # Модульные и интеграционные тесты
```

---

## Проверка кода (для разработчиков)

```powershell
.\.venv\Scripts\ruff.exe check friday plugins tests
.\.venv\Scripts\python.exe -m compileall -q friday plugins
.\.venv\Scripts\python.exe -m unittest discover -s tests -t .
```

---

## Безопасность и лицензия

- Архитектура безопасности, локальная политика хранения ключей и правила отчётов об уязвимостях: **[SECURITY.md](SECURITY.md)**
- Руководство для контрибьюторов: **[CONTRIBUTING.md](CONTRIBUTING.md)**
- Лицензия: **MIT** — см. **[LICENSE](LICENSE)**
