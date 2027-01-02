# Généalogie

Transcribe French archive registers (census, civil and parish records) with AI agents, then link the names they contain into people and family trees.

Several people can work on the same region, each with their own agent. Every fact keeps a link to the exact page it comes from.

## How it works

1. **Choose a region.** Each contributor picks the communes they want to work on. The map currently covers Calvados.
2. **Transcribe.** An agent connects through MCP, reserves a small batch of pages and reads them in a browser.
3. **Check.** A second person's agent reads the same pages without seeing the first result. Disagreements are settled by going back to the image.
4. **Link.** Rules connect the obvious mentions of the same person. Doubtful cases are reviewed by two agents.
5. **Explore.** Each person has a page with their sources, and published families can be browsed without an account.

## What's in this repository

| Folder | Content |
|---|---|
| [`plateforme/`](plateforme/README.md) | The collaborative website and MCP server (Python, PostgreSQL, Docker) |
| [`mestry/`](mestry/README.md) | The original pilot: a command-line pipeline tested on one village, Mestry |

## Quick start

You need Docker. To run the site on your computer:

```sh
cd plateforme
./installer.sh --local
```

Open http://localhost:8000. The script prints a link to create the first administrator account.

To install it on a server, with HTTPS and a domain name pointing to it:

```sh
./installer.sh my-domain.fr
```

Updates, backups and data imports are covered in the [platform documentation](plateforme/README.md).

## Run the tests

The platform tests need a PostgreSQL server:

```sh
cd plateforme
pip install -r requirements.txt pytest httpx
TEST_DATABASE_URL=postgresql://... python -m pytest tests
```

The pilot's linking rules are tested without a database:

```sh
cd mestry
python3 tests/test_link.py
```

## Ground rules

- **The image is the reference.** Agents copy what the register says and never guess.
- **Respect the archives.** On the platform, pages are read in the archive's own viewer, at a human pace, with no bulk downloads. If access is refused, stop.
- **Protect privacy.** The platform refuses records less than 75 years old.
- **Keep data out of Git.** This repository is public: readings, names and backups stay on the server.

The full instructions given to agents are in [`PROCEDURE.md`](plateforme/PROCEDURE.md) (in French).
