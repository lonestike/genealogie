# Mestry pilot: from archive pages to linked people

Goal: measure how many inhabitants of one village can be linked across records, how many get known parents,
and how many links are wrong. Scope: Mestry (Calvados), 1836-1900, 7 sources, about 800 views.

## Flow
    archive JSON list -> view links -> Claude reading -> records + mentions -> links -> people
       manifest           (view)          read              load             link    report

1. **manifest** stores the links to each view. No image, no browser.
2. **read** fetches one view, splits it in two halves (better resolution), has Claude Code read it, then deletes it.
3. **load** turns the raw JSON into records and mentions. Raw readings are never modified.
4. **link** compares mentions with plain rules, without any model. Each link keeps its score and evidence.
5. **report** prints the linkage rate, parent rate and false-link rate.

## Data model (schema.sql)
| Table | Meaning |
|---|---|
| source, view | register and page, with links and credit line |
| reading | raw output of one model on one view |
| record, mention, relation | what the page says: acts, names, stated kinship |
| link | our claim that two mentions are one person: score, evidence, status |
| person_mention | people, rebuilt from accepted links |
| gold | human-checked pairs, to measure error |

A *mention* is a name on a page. A *person* is a group of mentions. Keeping them apart makes every link reversible.

## Linking rules (rules-v1)
| Evidence | Points |
|---|---|
| First given name matches / another given name matches | 3 / 2 |
| Surname matches (spelling variants allowed) / married name | 3 / 2 |
| Birth year within 1 / within 3 years | 2 / 1 |
| Same full birth date | 4 |
| Each matching spouse, parent, child or sibling (max 3) | 3 |
| Same birthplace, same occupation | 1 each |

- Accepted: 9+ points **and** a matching relative or exact birth date. From 7 points otherwise: human review.
- Rejected: different sex, birth more than 3 years apart, two different full birth dates, or both names in one record.
- These weights are a first guess. Tune them on `gold`, then test on pairs not used for tuning.

## Run it (Mac, signed in to Claude Code with your plan)
    pip install pillow
    export CONTACT=you@example.org
    python3 tests/test_link.py
    python3 pipeline.py manifest sources.json
    python3 pipeline.py read --model opus --kind census --limit 5
    python3 pipeline.py read --model sonnet --kind census --limit 5
    python3 pipeline.py compare opus sonnet
    python3 pipeline.py load --model opus && python3 pipeline.py link && python3 pipeline.py report

If the plan limit is reached, the run stops. Start it again later: finished views are skipped.

## Rules of conduct
- One request every 5 seconds, identified user agent, stop on any HTTP error. Never work around a block.
- Publish data with the credit line and page link, not the images. Keep recent people and margin notes out.
- The JSON list is the one the archive's own viewer uses. It is undocumented and may change.

## Known gaps
- The census year may be printed on some views only. Without it `birth_year` is empty and linking is weak.
- Acts that run over two views are flagged (`continues`) but not joined yet.
- No screen yet for reviewing links or arbitrating two readings.
- `load` handles one model at a time and refuses to run once human decisions exist.
