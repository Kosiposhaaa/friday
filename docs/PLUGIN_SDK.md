# Friday External Plugin SDK (Level 4)

Пятница поддерживает сторонние Python-плагины в папке `plugins/` без каких-либо правок в ядре. Каждый внешний плагин изолирован по ошибкам, управляется из веб-панели во вкладке **«Модули»**, может иметь собственные настройки, быстрые команды, экшены фасадов и `SKILL.md`.

## Структура плагина

Создайте подпапку `plugins/<plugin_id>/` (допустимые символы в `plugin_id`: `a-z`, `0-9`, `-`, `_`, первый символ — буква):

```text
plugins/my_plugin/
├── plugin.json   # Обязательный манифест
├── main.py       # Точка входа с функцией register(api)
└── SKILL.md      # Опциональная инструкция для агента (подхватывается автоматически)
```

## Формат `plugin.json`

```json
{
  "id": "my_plugin",
  "name_ru": "Мой плагин",
  "name_en": "My Plugin",
  "desc_ru": "Короткое описание для панели",
  "desc_en": "Short description for web panel",
  "version": "1.0.0",
  "author": "Your Name",
  "category": "external",
  "entry": "main.py",
  "default_enabled": false,
  "has_background_service": false,
  "prompt_hint": "Короткая подсказка для LLM, пока плагин включён",
  "settings_schema": [
    {
      "key": "interval_sec",
      "type": "number",
      "label_ru": "Интервал (сек)",
      "label_en": "Interval (sec)",
      "default": 60,
      "min": 5,
      "max": 3600
    }
  ]
}
```

## Объект `PluginAPI` (`register(api)`)

В `main.py` определите функцию `register(api)`:

- `api.register_fast_route(name, priority, handler, description="")` — регистрирует детерминированный голосовой/текстовый маршрут в `FastRouteRegistry`. Принимает функцию `handler(low_no_wake: str) -> str | None`.
- `api.register_action(facade, actions, handler)` — добавляет новое действие в один из существующих LLM-фасадов (`system`, `presets`, `memory`, `browser`, `desktop_ui`, `media`, `google_mail`). Автоматически отсекается, если плагин выключен.
- `api.subscribe(topic, handler)` / `api.emit(topic, data)` — подписка и публикация событий в `friday.core.event_bus`.
- `api.register_lifecycle(start=None, stop=None, is_running=None)` — хуки фонового потока/таймера под защитой Health Guard.
- `api.get_config()` / `api.save_config(values)` — чтение и атомарное сохранение настроек в `data/plugin_configs/<id>.json` с учётом значений по умолчанию из `settings_schema`.
- `api.log(message)` — запись события в журнал Пятницы.

## Жизненный цикл и горячая перезагрузка

1. При выключении плагина в панели автоматически вызывается его `stop()` и снимаются все его fast-роуты, фасадные экшены, EventBus-подписки, `prompt_hint` и `SKILL.md`.
2. Кнопка **«Пересканировать»** в панели (`POST /api/plugins/reload`) перечитывает папку `plugins/` на лету без перезапуска ассистента.
3. Любая ошибка в `plugin.json` или `register(api)` изолируется внутри карточки плагина и не влияет на ядро Пятницы.
