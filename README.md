# BlueSky Bot

Автономный AI-бот для [Bluesky](https://bsky.app): посты, engagement, тренды «Актуальные», Thompson-bandit обучение и safety-гейты. Язык контента по умолчанию — **английский** (аудитория Bluesky).

**Аккаунт в проде (пример):** `olj1.bsky.social`  
**SoT кода:** [`app/`](app/) → в деплое flat-копия в `/opt/bluesky-bot/`

---

## Возможности

| Область | Что делает |
|---------|------------|
| **Постинг** | Стратегии из `bot_config` (news / viral / dynamic / theme / poll / insight…), quality pipeline, картинки через OpenRouter |
| **Engagement** | Like / follow / smart engagement с бюджетом и whitelist; качественные replies — до 3 в день |
| **Тренды** | Bluesky `getTrends` («Актуальные») → темы для постов + engagement (`trends` / `trends_engagement`) |
| **Обучение** | Thompson bandits стратегии и формата, credit 6h/24h; `engagement_learning` выключен, вес follower reward равен 0 |
| **Аналитика роста** | Временные окна baseline, покрытие follower-когорт, follow-back 7d / retention 30d, снимки собственных постов 1h/6h/24h/7d |
| **Safety** | `SafetyGovernor` (бюджет / followers shock); `llm_retro.dry_run` — LLM только пишет отчёты, пока не сняли dry_run |
| **Устойчивость** | Retry/backoff, state JSON, action ledger, single-instance lock |

Архитектура: composition root `app/bluesky_bot_v2.py` + порты/сервисы (publish, learning, auth, media, health, strategies). Подробнее — [ADR-001](ai_docs/develop/architecture/2026-10-19-layering-and-ports.md), [ADR-002](ai_docs/develop/architecture/ADR-002-policy-learner-bandit.md).

---

## Быстрый старт (Ubuntu 24.04+)

### Вариант 1: одна команда

```bash
curl -sSL https://raw.githubusercontent.com/OLGShow/BlueSky-bot/main/install.sh | bash
```

### Вариант 2: APT

```bash
echo "deb [trusted=yes] https://olgshow.github.io/BlueSky-bot/apt stable main" \
  | sudo tee /etc/apt/sources.list.d/bluesky-bot.list
sudo apt update
sudo apt install bluesky-bot
```

### Локальная разработка

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate
pip install -r requirements.txt
cp env.example .env   # заполнить BLUESKY_* и OPENROUTER_API_KEY
python verify_bot.py --smoke
```

---

## Настройка

### Секреты — `/etc/bluesky-bot/.env` (или локальный `.env`)

```bash
BLUESKY_HANDLE=your-bot.bsky.social
BLUESKY_PASSWORD=your-app-password   # App Password из настроек Bluesky
OPENROUTER_API_KEY=sk-or-v1-...
BOT_LANGUAGE=en
```

Полный шаблон: [`env.example`](env.example).

### Поведение — `bot_config.json`

SoT в корне репо; на хосте процесс читает **`/opt/bluesky-bot/bot_config.json`** (WorkingDirectory). Зеркало ops: `/etc/bluesky-bot/bot_config.json` — держите в синхроне.

Ключевые блоки:

| Ключ | Назначение |
|------|------------|
| `post_strategies` | Веса стратегий постинга |
| `activity_budget` / `scheduling` | Лимиты и расписание |
| `learning_parameters` / `format_learning` / `engagement_learning` | Bandits + credit; сейчас `engagement_learning.enabled: false`, `followers_reward_weight: 0.0` |
| `safety_governor` | Freeze при шоке бюджета / фолловеров |
| `llm_retro` | Недельный LLM-ретро; **`dry_run: true`** пока нет статистики |
| `trends` | `getTrends`: посты + engagement |

Критерии снятия `llm_retro.dry_run`: [`ai_docs/develop/plans/2026-10-19-llm-retro-dry-run-criteria.md`](ai_docs/develop/plans/2026-10-19-llm-retro-dry-run-criteria.md).

После правки конфига на хосте:

```bash
# синхронизировать /opt и /etc, затем:
sudo systemctl restart bluesky-bot
```

### Аналитика роста

```bash
python scripts/growth_baseline.py --path . --out reports/growth_baseline.json
```

- `window_start` / `window_end` задают границы окна; `session_stats_7d` и `log_metrics_7d` не смешиваются с накопленными `*_all_logs`. Посты, лайки, подписки и ошибки считаются по приращениям нарастающих счётчиков, с учётом ротации логов и новых PID.
- Даты без часового пояса в `bot.log` интерпретируются в локальной зоне хоста; для другого источника укажите `--log-timezone UTC` или имя IANA-зоны. Поля `session_stats_basis` и `log_naive_utc_offset_hours` фиксируют способ расчёта.
- Публичные чтения профиля, подписчиков и метрик постов используют `https://public.api.bsky.app`; авторизация и операции записи остаются на основном ATProto-клиенте.
- Восстановленная ATProto-сессия подтверждается через `refreshSession`. При отозванном refresh-token сохранённая сессия очищается и выполняется обычный credential login, а не ложное успешное восстановление.
- `follower_cohort` содержит `coverage_matches_profile` и `usable_for_retention`: несовпадающая с фактическим счётчиком когорта не используется для выводов об удержании.
- `follow_outcomes` отдельно показывает follow-back 7d и `retained_30d`; у незрелых когорт rate равен `null`.
- `post_performance` агрегирует снимки `likes` / `replies` / `reposts` на 24h и 7d по зрелым постам, включая разрез по форматам и стратегиям. Это совокупная вовлечённость, а не число уникальных людей и не атрибуция подписчиков. Данные объединяются из рабочего state и долговременного журнала, поэтому очистка `successful_posts` не стирает прошлые результаты.
- `publication_stats_7d` считает уникальные URI подтверждённых публикаций; `session_stats_7d` остаётся независимой диагностикой счётчиков процесса. `post_counter_discrepancy_7d` показывает расхождение, а не подменяет один источник другим. Старые записи `backfill_post` не считаются новыми публикациями.

Снимки 1h/6h/24h/7d хранятся в записях `successful_posts` и дублируются в append-only `reports/publication_events.jsonl`. Журнал также получает каждую подтверждённую ATProto публикацию. Его сбой записи не превращает уже опубликованный пост в ошибку и не вызывает повторную отправку. Ошибка API не записывается как нулевая вовлечённость; 7d-наблюдение не начисляет credit bandit'ам. После рестарта backfill ограничен 10 snapshot-only запросами, а обычное восстановление learning credit продолжается отдельно.

При смене `follower_analytics.mode` старое состояние когорты архивируется рядом с state-файлом и создаётся новый baseline: DID нельзя восстановить из прошлых хешей, поэтому выдуманный churn не рассчитывается. Текущий режим `full` хранит полные DID, а частота запросов и pagination не меняются.

Перед генерацией изображения и загрузкой link preview текст проходит тот же quality pipeline, что и перед публикацией. Дополнительный authenticity guard непосредственно перед `send_post` отклоняет неподтверждённый личный опыт даже при обходе обычной стратегии; обычные мнения без claimed experience разрешены.

---

## Карта репозитория

```text
app/                  # SoT runtime Python (не править «только opt»)
  bluesky_bot_v2.py   # composition root / цикл
  strategies/         # extracted post strategies
  trends.py           # getTrends client + theme pick
  trends_engagement.py
  publish_orchestrator.py / learning_orchestrator.py / …
tests/                # hermetic unit tests
packaging/            # .deb build, sync-opt-from-sot.sh
opt/bluesky-bot/      # deploy mirror (синк из app/)
systemd/              # unit SoT для пакета
docs/ops/             # ops / install notes
ai_docs/              # ADR, audits, plans, reports
agents/               # agent playbooks
bot_config.json       # поведение (не секреты)
```

Синк зеркала:

```bash
bash packaging/sync-opt-from-sot.sh
```

---

## Основные модули (`app/`)

| Модуль | Роль |
|--------|------|
| `bluesky_bot_v2.py` | Lifecycle, wiring ports, thin delegates |
| `bot_cycle.py` | Основной цикл |
| `publish_orchestrator.py` / `publication_history.py` | Оркестрация scheduled post + долговременный журнал публикаций и метрик |
| `learning_orchestrator.py` | Bandit pick / credit / safety status |
| `policy_learner.py` / `engagement_learner.py` | Thompson sampling |
| `safety_governor.py` / `llm_retro.py` / `follower_tracker.py` | Wave 3 autonomy |
| `trends.py` / `trends_engagement.py` | «Актуальные» |
| `engagement_service.py` / `smart_engagement.py` | Engagement слой |
| `content_service.py` / `quality_pipeline.py` | Контент + quality |
| `auth_service.py` / `media_service.py` / `health_service.py` | Thin-shell сервисы |
| `state_service.py` / `resilience_service.py` | State + retry |
| `verify_bot.py` | Smoke / verification suite |

---

## Ops (systemd)

Типичный хост: unit `bluesky-bot`, cwd `/opt/bluesky-bot`.

| Путь | Что |
|------|-----|
| `/opt/bluesky-bot/` | Код + рабочий `bot_config.json` |
| `/etc/bluesky-bot/` | `.env`, копия конфига |
| `/var/lib/bluesky-bot/` | State (если так настроено пакетом) |
| `/etc/systemd/system/bluesky-bot.service` | Unit |

### Статус и логи

```bash
systemctl status bluesky-bot --no-pager
journalctl -u bluesky-bot --since "10 min ago" --no-pager
```

### Обновление пакета

```bash
sudo apt update && sudo apt install --only-upgrade bluesky-bot
```

### Переустановка / удаление

```bash
sudo apt install --reinstall bluesky-bot
# полное удаление:
sudo apt purge -y bluesky-bot
sudo apt autoremove -y
sudo rm -f /etc/apt/sources.list.d/bluesky-bot.list
```

### Deploy-verify (обязательно после ручного scp)

Не считать «ок» только по `scp` / `active`. Чеклист: [`.cursor/rules/deploy-verify.mdc`](.cursor/rules/deploy-verify.mdc) — SHA256 SoT↔`/opt`, оба конфига, PID ≥ mtime, нет Traceback, smoke import.

---

## Тесты и CI

```bash
python verify_bot.py --smoke
python -m pytest -q
python -m unittest discover -s tests -v
```

- GitHub Actions: unittest на PR/push.
- `.deb` публикуется при `push` в `main` (релевантные пути); версия push-сборок: `3.1.<github_run_number>`.

---

## Документация

| Документ | О чём |
|----------|--------|
| [`docs/ops/`](docs/ops/) | Установка и эксплуатация |
| [`app/README.md`](app/README.md) | SoT ↔ sync |
| [`opt/README.md`](opt/README.md) | Локальное зеркало /opt |
| [`ai_docs/develop/architecture/`](ai_docs/develop/architecture/) | ADR (ports, PolicyLearner) |
| [`ai_docs/develop/audits/`](ai_docs/develop/audits/) | Architecture / layout scores |
| [`ai_docs/develop/plans/`](ai_docs/develop/plans/) | Планы оркестраций |
| Secret rotation | [`ai_docs/develop/architecture/2026-09-15-secret-rotation-runbook.md`](ai_docs/develop/architecture/2026-09-15-secret-rotation-runbook.md) |
| Opkg (не основной путь) | [`packaging/OPKG-ALTERNATIVE.md`](packaging/OPKG-ALTERNATIVE.md) |

---

## Безопасность

- Секреты задаются через `.env` и не коммитятся в git.
- `ALLOW_PICKLE_MIGRATION=0` по умолчанию — без небезопасной миграции pickle.
- Compliant mode отключает автоматические упоминания. Содержательные replies разрешены через `reply_engagement` и quality gate, с лимитом `max_replies_per_day: 3`.

---

Последнее обновление: 2026-11-25 (authenticity до публикации и media, долговременный журнал метрик, полная follower-когорта, проверка восстановленной ATProto-сессии).
