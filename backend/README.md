# MockPlant Backend

## Local dev setup

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
# adjust .env if needed; for dev tests you can use SQLite
alembic upgrade head
python -m app.cli init-admin admin admin123
uvicorn app.main:app --reload
```

## Tests

```bash
pytest -v
```
