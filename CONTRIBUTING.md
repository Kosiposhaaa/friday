# Участие в разработке (Contributing)

Спасибо за интерес к развитию **Пятницы**!

## Подготовка локального окружения

Рекомендуется **Python 3.11** (под него зафиксирован `requirements.lock`):

```powershell
git clone https://github.com/Kosiposhaaa/friday.git
cd friday
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
copy .env.example .env
```

Добавьте хотя бы один ключ ИИ (`GEMINI_API_KEY`, `GROQ_API_KEY`, ключ `Z.ai`) или настройте локальную **Ollama** в `.env` / веб-панели, затем запустите:

```powershell
.\.venv\Scripts\python.exe -m friday.main
```

## Проверки перед Pull Request

1. Проверка байткода:
   ```powershell
   .\.venv\Scripts\python.exe -m compileall -q friday plugins
   ```
2. Линтер (ruff):
   ```powershell
   .\.venv\Scripts\ruff.exe check friday plugins tests
   ```
3. Проверка синтаксиса собранного JS веб-панели (требуется Node.js):
   ```powershell
   .\.venv\Scripts\python.exe -c "import pathlib; pathlib.Path('cache').mkdir(exist_ok=True); from friday.ui.web_panel import _build_panel_js_bundle; open('cache/_bundle.mjs','wb').write(_build_panel_js_bundle())"
   node --check cache/_bundle.mjs
   ```
4. Полный прогон тестов:
   ```powershell
   .\.venv\Scripts\python.exe -m unittest discover -s tests -t . -v
   ```

## Правила

- Держите модули в `friday/` компактными и не хардкодьте личные пути, ключи или пользовательские домены.
- Никогда не коммитьте `.env`, `memory.db`, `recall.db`, `profile.md`, `*.session`, `vault.*` и файлы с учётными данными.
- В `friday/ui/static/panel.html`, `friday/ui/static/js/*.js` и `friday/ui/island.py` используйте inline SVG-иконки вместо сырых Unicode-эмодзи.
- Для новых маршрутов Fast Router, мостов, ключей i18n и правил безопасности добавляйте тесты в `tests/`.
