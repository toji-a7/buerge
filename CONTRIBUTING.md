# Contributing

Bürge is an early prototype. What helps most right now is feedback on the idea, criticism of the
approach, and small, focused fixes.

## Feedback and questions

Open an issue. Say what you expected and what happened, or what you think is wrong with the idea.

## Run it locally

You need Docker with Docker Compose.

```bash
cp .env.example .env
docker compose up --build
```

The app runs at http://localhost:8010. [docs/development.md](docs/development.md) describes the API,
the agent simulator and how to run the tests. Please run `ruff check .` and `pytest` before you open
a pull request; CI runs both, plus `pip-audit`.

## Conventions

- Everything is in English: code, comments, UI, API and docs.
- Keep it simple. This is a prototype for showing and discussing the idea, not a product.
- No home-made cryptography. Use established libraries and reviewed constructions.
- Never commit secrets. Settings go in `.env`, which git ignores.

## License

By contributing, you agree that your contribution is licensed under the
[Apache License 2.0](LICENSE), like the rest of the project.
