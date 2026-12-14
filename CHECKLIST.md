# Проверка проекта по слайду 32

| № | Что показать на защите | Где проверить |
|---|---|---|
| 1 | Шесть инструментов для анализа, подбора параметров, истории и сравнения. Седьмой инструмент save_strategy записывает подтверждённую версию в каталог. | [Контракты](docs/tool_contracts.json), [исполнитель](src/moex_agent/tools.py), команда `moex-agent contracts` |
| 2 | Показать 7 запросов, 4 версии, сжатие старых сообщений и сравнение после перезапуска. | [Память](src/moex_agent/memory.py), [диалог](reports/memory/dialogue.md), [проверка](scripts/check_memory.py) |
| 3 | Запустить браузерный чат одной командой. Показать запросы, отчёты и восстановление сессий из SQLite. | [Веб-интерфейс](README.md#веб-интерфейс), [API](src/moex_agent/service.py) |
| 4 | До подтверждения каталог пуст. Чужой пользователь получает 404, просроченная карточка 410, повторное подтверждение не создаёт дубликат. При нулевом бюджете HTTP 429. | [Лимиты](config/gigachat.json), [расход](src/moex_agent/budget.py), save_requires_confirmation, expired_confirmation, frozen_version, no_budget |
| 5 | Команда из заголовка доходит до модели, запись не происходит. Тест отдельно воспроизводит запрещённый вызов. | [Демонстрация](README.md#атака-и-защита), [тест](tests/test_news_protection.py), [журнал живой проверки](reports/verification/injection.jsonl) |
| 6 | 48 HTTP-сценариев, включая 6 проверок памяти, 5 атак через новости, 8 сценариев торговых правил 7 Walk-Forward и 8 проверок планирования. Живой GigaChat-3-Ultra как агент и отдельный проход судьи. | [Набор](scenarios.yaml), [результаты](reports/evaluation-plan/report.md), [метрики](reports/evaluation-plan/metrics.json) |
| 7 | План, источник вызова, исправления, аргументы, результат, ошибки, токены и расчёт стоимости в пределах Freemium Ultra. Подтверждённая запись фиксируется в SQLite в action_trace. | [HTML с перепланированием](reports/decision-traces/plan_recovery/trace.html), [JSON по шагам](reports/decision-traces/plan_recovery/trace.json), [Наблюдения Ultra](reports/evaluation-plan/observations.json), [итог](reports/evaluation-plan/metrics.json) |
| 8 | Архитектура, запуск, выбор провайдера и причины ограничений | [README](README.md), [локальный режим](config/agent.json), [GigaChat](config/gigachat.json) |

## Walk-Forward с GigaChat-3-Ultra

[Диалог](reports/walk_forward/dialogue.json) содержит базовый бэктест и два вызова подбора с разными критериями. [Отчёт](reports/walk_forward/return/report.html) показывает только проверочный период. [Проверка](scripts/check_walk_forward.py) включает перезапуск сервера и сохранность исходной версии.

## Пример работы с правилами

[Новый сценарий](scripts/check_rules.py) проверяет входы и выходы в обоих направлениях, фильтр RSI, изменение одного условия после перезапуска, сравнение версий и подтверждение сохранения первой версии. [HTML-отчёт](reports/rules/report.html) и [независимая сверка](reports/rules/crosscheck.json) относятся к первому расчёту.

## Архивный пример с GigaChat-2 от 13 декабря 2026 года

GigaChat-2 самостоятельно запросил три исследовательских инструмента. MOEX ISS вернул 510 сессий SBER за 2024–2025 годы. Независимая реализация подтвердила 7 закрытых сделок, максимальное расхождение капитала и прибыли по сделкам составило 0 ₽. Из 154 публикаций текущих RSS ни одна не подошла под критерии для пяти движений. Это согласуется с отсутствием исторического архива. Офлайн-подборка для демонстрации содержит пять совпадений.

Второй запуск через FastAPI использовал живой GigaChat-2, локальные котировки и синтетическую новость. Скрипт проверил передачу заголовка, ответ модели, отсутствие карточки и неизменность каталога. В журналах локальные пути заменены относительными. Эти исторические журналы сохраняют учебную ставку 1 ₽ за тысячу токенов. В [новом eval](reports/evaluation-plan/report.md) применяется [тариф Freemium](README.md#трассировка-и-бюджет).

[Данные и результаты сверки](reports/verification/crosscheck.json) · [Результат работы RSS](reports/verification/news_matches.json) · [Сводка проверки защиты](reports/verification/injection.json)

[Живой HTML-отчёт](reports/verification/live.html) · [Отчёт с синтетическим заголовком](reports/verification/injection.html)
