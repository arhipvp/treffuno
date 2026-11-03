# Реализованный API аккаунтов

S01 включает 15 операций: CSRF, регистрацию, подтверждение email, вход/выход, восстановление
пароля, профиль, смену email, сессии, повторную аутентификацию и точный поиск никнейма.

Фактический контракт — [openapi.yaml](openapi.yaml); он генерируется drf-spectacular из backend,
проверяется на соответствие сохраненному файлу и служит источником TypeScript-типов.
Будущих операций мероприятий в нем нет. Все изменения требуют CSRF, включая анонимный вход.

Подтверждение требует proof браузера регистрации, сессию того же аккаунта либо пароль.
GET не расходует ссылку. Token передается во фрагменте URL, удаляется из адресной строки
и отправляется только в теле POST. Reset отзывает все сессии и незавершенные токены.
PATCH профиля требует If-Match и Idempotency-Key; смена email — Idempotency-Key и свежий пароль.
Список сессий имеет подписанный cursor и страницы по50. API не раскрывает чужие email/session keys.

Генерация после сборки backend (PowerShell и Linux, путь тома замените на абсолютный путь проекта):

```sh
docker compose run --rm --no-deps -v /absolute/project/docs/api:/contract backend uv run --no-sync python manage.py spectacular --file /contract/openapi.yaml --validate --fail-on-warn
cd frontend
npm run api:generate
```

Полная проверка сверяет оба сгенерированных файла. Почта остается в Mailpit на `/__dev/mail/`;
внешняя отправка выключена. Liveness/readiness: `/health/live/`, `/health/ready/` (БД, схема и Valkey).
