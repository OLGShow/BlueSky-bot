# BlueSky-bot — план разработки и статус (2026-12-08)

**Прод:** `192.168.2.6` (Tanix TX9 Pro / Armbian), unit `bluesky-bot`, cwd `/opt/bluesky-bot`
**Репозиторий:** `G:\cursor\BlueSky-bot` (ветка `main`)
**Исходный план:** `C:\Users\gorel\.opencode\plan\bluesky-bot-update-improvement-2026-12-04.md` (устарел, этот документ его заменяет)
**Цель:** замкнутый контур обучения, работающие изображения, качественный контент, измеримый рост.

---

## 1. Текущее состояние (проверено 08.12.2026)

- Сервис `active`, **NRestarts=0** (без рестартов с 04.12), память ~170 МБ при лимите 512 МБ.
- Health-check на проде: **Overall OK**, exit 0 (heartbeat 50 мин, image fail 0%, retro 4.2 дня, guard drop 0.3%, диск 28.7% свободно).
- `pytest -q`: **691 passed, 3 skipped**.
- Подписчики: 2745 (на 04.12), +31/7д ≈ 4.4/день.
- Guard: `mean_reward=0.1451`, `credit_mass=271.15` (+5.2/день с 04.12), `top_arm_share=0.197`.
- Теги: `prod-2026-12-04`, `prod-2026-12-04-w1w2`, `prod-2026-12-04-w3`, `prod-2026-12-08-w4`, `prod-2026-12-08-w5`, `prod-2026-12-08-w5.1`.

---

## 2. Что уже сделано

| Этап | Статус | Коммиты / итог |
|---|---|---|
| W0. Заморозка и коммит прода | ✅ | `c73c1f3`, `f8d8c88`, тег `prod-2026-12-04` |
| W1. Контур обучения | ✅ | periodic retro из `BotCycleRunner.tick`, guard 1/сутки, expiry `proposed`-гипотез, `retro_health` в weekly report |
| W2. Изображения | ✅ | `google/gemini-2.5-flash-image`, проверено 10/10 на хосте, `image_fail_rate` в статистике |
| W3.1. Качество контента | ✅ | source_url из link-card считается источником, TRUTHFULNESS RULES в промптах, счётчики отказов |
| W4. Аналитика когорты | ✅ код, ⏳ не задеплоен | `a8c3898`, `15d17f9`: `coverage_gap_reason`, порог 0.98, retention только на зрелой когорте, follow-back по источнику/теме, 11 тестов |
| W3.2. Контентный эксперимент | ✅ инструменты, ⏳ не запущен | `8a62103`: `docs/ops/content_experiment.md`, `scripts/content_experiment_report.py`, 10 тестов |
| W5.1. Конфиги | ✅ задеплоено | `/etc/bot_config.json` удалён как ложный SoT (бэкап на хосте), `build-deb.sh`/`conffiles` поправлены, `docs/ops/configuration.md` |
| W5.3. Мониторинг | ✅ задеплоено | `scripts/prod_health_check.sh` + `app/health_report.py` (9 проверок), `docs/ops/monitoring.md`, пороги heartbeat 120/240 мин, локальное/UTC время разбирается корректно |

**Что писалось сабагентами и потребовало исправлений:** B отчитался о несуществующем коммите, D первая попытка пустая, C и B-fix не добавили тесты/ошиблись с timezone. Все отчёты проверялись независимо.

---

## 3. Мультиагентный протокол

1. **Один файл — один владелец.** Пакеты не пересекаются по файлам.
2. **Изоляция:** каждый агент работает в отдельном git worktree (`opencode.worktree_create`), своя ветка `ws/<пакет>`.
3. **Прод трогает только Release-агент (или главная сессия).** Остальные агенты не используют ssh/scp.
4. **Конфиги** (`bot_config.json`, `.env`) меняет только Ops-поток.
5. **Перед merge:** полный `pytest -q` + `git status` чистый. После изменения `app/` — `bash packaging/sync-opt-from-sot.sh`.
6. **Одно изменение за релиз:** нельзя одновременно менять follow-лимиты, частоту постов и форматы контента.
7. **Лимиты прода:** не более 5 постов/день, retro не чаще 1 раза в UTC-сутки.
8. **Проверка отчётов агента обязательна:** diff, тесты, реальный запуск. Отчёты агентов не считать доказательством.

**Роли:** `ops-agent` (конфиги, packaging, docs/ops), `monitoring-agent` (health-check), `analytics-agent` (follower/follow), `content-agent` (форматы, отчёты), `release-agent` (merge, деплой, теги, манифесты).

---

## 4. Оставшиеся задачи

### P0 (сделать в ближайший релиз)
1. **Деплой W4:** скопировать `follower_analytics.py` на прод, `systemctl restart bluesky-bot`, проверить health-check/heartbeat/Traceback, обновить манифест.
2. **Запустить отчёт W3.2 на проде:**
   `python3 scripts/content_experiment_report.py --events /opt/bluesky-bot/reports/publication_events.jsonl --out-dir /opt/bluesky-bot/reports`
   (не требует рестарта; зафиксировать baseline перед стартом эксперимента).

### P1 (наблюдение, 14 дней)
3. **W3.2 эксперимент форматов** по `docs/ops/content_experiment.md`: format_a = практический разбор/чеклист, format_b = аргументированное мнение с вопросом. Метрики 24h/7d: replies/post, reposts/post, доля постов с обсуждением. Цели: ≥0.25, ≥0.08, ≥25%.
4. **W4 follow-эксперимент:** сравнить `suggestions` vs `timeline` по follow-back 48h/7d, темы culture/climate/tech/ai; не увеличивать объём follow. Цели: 48h ≥10%, 7d ≥6%.
5. **Мониторинг:** ежедневный `prod_health_check.sh` (cron `*/15` или раз в день), проверить срабатывание алертов вручную.

### P2 (по данным наблюдения)
6. Cohort coverage: диагностировать gap 2085/2745 (pagination/api_limit/blocked/deleted) до ≥98%.
7. Память: 7-дневный профиль; при пике >450 МБ поднять `MemoryMax` до 640 МБ или уменьшить кэши.
8. Диск: 28.7% свободно, следить при росте `bot.log`.

---

## 5. Что НЕ делать

1. Не снимать `llm_retro.dry_run` до критериев из `ai_docs/develop/plans/2026-10-19-llm-retro-dry-run-criteria.md`.
2. Не включать `engagement_learning` без пересмотра калибровки наград.
3. Не включать `followers_reward_weight` до зрелой и покрытой когорты.
4. Не менять одновременно follow-лимиты, частоту постов и форматы.
5. Не увеличивать постинг выше 5/день.
6. Не оценивать обучение только по лайкам: основной сигнал — replies/reposts и удержание.

---

## 6. KPI

| Метрика | Сейчас | Цель |
|---|---:|---:|
| Followers/day (7d) | 4.4 | ≥5.0 |
| Follow-back 48h | 8.8% | ≥10% |
| Follow-back 7d | 4.7% | ≥6% |
| Replies/post 24h | 0.145 | ≥0.25 |
| Reposts/post 24h | 0.039 | ≥0.08 |
| Посты с обсуждением 24h | ~13% | ≥25% |
| Mean reward | 0.145 | ≥0.16 |
| Credit/day | ~5.2 | ≥5 |
| Top arm share | 0.197 | <0.5 |
| Image failure rate | 0% | <10% |
| Cohort coverage | 75.96% | ≥98% |
| Tracebacks / рестарты (7d) | 0 / 0 | 0 / 0 |

---

## 7. Артефакты

- Манифесты деплоя: `reports/deploy_manifest_2026-12-04.json`, `reports/deploy_manifest_2026-12-08.json` (gitignored).
- Health-report на проде: `/opt/bluesky-bot/reports/health_YYYY-MM-DD.json`.
- Отчёт эксперимента: `/opt/bluesky-bot/reports/content_experiment_YYYY-MM-DD.json/.md`.
- Бэкапы прод-состояния: `/opt/bluesky-bot/backups/2026-12-04-pre-w1/`, `/opt/bluesky-bot/backups/2026-12-08-pre-w5/`.
