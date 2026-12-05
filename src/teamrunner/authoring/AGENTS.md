# Writing a TeamRunner team

These are instructions for an AI assistant asked to write a TeamRunner team
from a plain-language description. TeamRunner runs teams of AI agents from
text files: **you write files, never code.** The person you are helping may
not read YAML; they will check your work with `teamrunner explain`.

This guide covers the implemented team format. Experiments are a separate
workflow described in the README; richer organizations (managers, whiteboards,
subteams and parallel flow) are not implemented yet.

## How to work

1. **Understand the job.** Who is on the team, what each member does, in
   what order, who decides what, which tools anyone needs, and what the
   team is given to work on. If the description leaves a choice open, make
   the simplest choice and say so at the end.
2. **Start from an example when one fits** (`teamrunner new <name> --from <example>`),
   or from nothing (`teamrunner new <name>`). The examples, simplest first:
   - `demo` — a short debate using the limited hosted demo service, with no user key
   - `round_robin` — three members, no `chair.md`: one turn each in filename order
   - `multi_agent_debate` — a chair: two debaters for three rounds, then a judge
   - `hiring_committee` — three members choose a candidate, each knowing facts
     the others don't, and a clerk records the decision
   - `orchestrators_lite` — five engineers review code, sharing a model profile,
     with two inputs
   - `fact_checked` — the debate with a fact checker who can send a speech
     back, a public-page reader toolkeeper and a Python sandbox toolkeeper
   - `reference_check` — checks a paper's references: a file as input, three
     toolkeepers, and a decision that can stop the run
   - `connector_demo` — two members, each with one connection's tool
     (`gmail.search_threads`, `gcal.list_events`): the smallest team that
     uses the person's own accounts
3. **Write the files** described below.
4. **Run `teamrunner validate --offline --json <folder>`** and fix every error. Each
   error has a file, a line, the offending value and a suggested fix.
   Repeat until it reports `"ok": true`. Plain `validate` additionally checks
   provider keys and model availability; use it when those are configured.
5. **Run `teamrunner run --rehearse <folder>`.** It runs the flow with no
   model, placeholder words and random answers, for free. Check the turns
   come in the order you meant.
6. **Show the person `teamrunner explain <folder>`** and tell them what you
   chose that the description did not say. Do not run the team for real
   unless asked: real runs cost money.

## The files

A team is a folder:

```
my_team/
├── team.yaml          the team's charter (required)
├── chair.md           who acts when (optional)
├── for.md             a member: its file name is its name
├── judge.md
├── web.md             a toolkeeper: a member who holds a tool
└── models/            model profiles (optional, top of the package only)
    └── careful.yaml
```

Never write `id:` or `parent_id:` lines; TeamRunner writes them. Never put an
API key in any file. Keep every name to letters, digits and underscores.

### `team.yaml`

```yaml
name: debate
description: Two debaters argue a topic for three rounds; a judge decides

message_goes_to: topic          # which input `--message "..."` fills (optional)

default_inputs:                 # last: each input the prompts use, with its default
  topic: "Should cities ban cars downtown?"
```

- `name` (defaults to the folder's name), `description` (one line).
- `default_model:` — a model for every member that names none (see Models).
- `message_goes_to:` — needed only when there are several inputs. With one
  input, or one named `message`, it is found by itself.
- `default_inputs:` — every `{{input}}` the prompts use, with the value used
  when a run gives none. An input with no default must be given at every run.
  A team whose prompts use no `{{input}}` takes no task and runs as it is.
- Nothing else. There is no `defaults:`, `uses:` or `report_from:`.

### A member: `<name>.md`

Settings on top between `---` lines, then the member's instructions as plain
prose, written to the member ("You are…").

```markdown
---
description: Checks the factual claims in the latest speech
model: openai/gpt-6-luna
params:
  reasoning_effort: low
output:
  verdict: [pass, fail]
  reasons: ""
---
You are a neutral fact checker. Examine the latest speech on {{topic}}
for checkable factual claims...

Set verdict to fail only if a claim is materially false...
```

- **The file name is the member's name.** Leading digits and underscores are
  dropped (`01_for.md` is `for`). There is no `name:` line.
- `description` — one line, for people.
- `model` — every member needs one, here or as the team's `default_model`.
- `params` — model settings, and only these: `temperature`, `top_p`, `top_k`,
  `max_tokens`, `max_completion_tokens`, `seed`, `stop`, `presence_penalty`,
  `frequency_penalty`, `reasoning_effort`, `verbosity`, `thinking`. Models refuse
  some settings: GPT-5 takes only temperature 1 while it reasons, so leave
  `temperature` out for reasoning models. `run` and `validate` check every
  member's settings before any turn.
- `output` — typed answers the member gives besides its words. Only typed
  answers can steer the flow.
  - `verdict: [pass, fail]` — a choice; options are single words
  - `reasons: ""` — text
  - `score: 0` — a number; `ok: false` — true or false
  - long form: `verdict: {type: choice, options: [pass, fail]}`
- The prompt may use the team's inputs as `{{topic}}`. A member whose prompt
  does not use an input is not given it.
- Each turn the member reads its instructions, then everything said so far,
  each part labelled with who said it, ending "It is your turn." When its
  step has a stage (`judge:verdict`) it reads "It is your turn. Stage:
  verdict." — so a member that acts more than once can be told in its
  instructions what to do at each stage. It is not told the round number;
  say how many rounds there are in its instructions if it should know.
- A file in the folder without the `---` block on top (a README, notes) is
  not a member and is ignored.

### A toolkeeper: a member who holds a tool

Only toolkeepers touch tools. A toolkeeper has no model and no prompt: it
decides who may use its tool by its `access:` table, and its text is the
sign on its door, which every member it lets in is shown.

```markdown
---
description: Searches the web for the fact checker and the judge
kind: toolkeeper
tools:
  web_search_brave: {max_results: 5, calls_per_turn: 2}   # one tool; the base terms
access:
  fact_checker: {calls_per_turn: 6}   # changed terms: each one written replaces that base term
  judge: standard                     # the base terms
---
I search the web. Send me a query and I return the top five results.
```

- **One tool per toolkeeper.** A member who needs two tools asks two
  toolkeepers. Name the file after what it offers (`web.md`, `sandbox.md`).
- `access:` lists members by name: `standard`, `deny`, or changed terms.
  **Anyone not listed is refused.** `others: standard` lets everyone else in.
  Changed terms change only the settings they name; the rest stay as in the base terms.
- `web_search_brave` needs the person's own Brave Search key, `BRAVE_API_KEY`, in
  `~/.teamrunner/.env`. Tell them so.
- The free demo model (`teamrunner/demoLLM`) cannot run a member who may use a
  toolkeeper. A team with tools needs a model the person has a key for.
- The tools, and the limits each understands:

| Tool | Does | Its limits |
|---|---|---|
| `web_search_brave` | a query → titles, links and snippets (Brave Search); the run log keeps the query, not the results, unless `keep_results: true` | `max_results`, `domains`, `keep_results` |
| `read_page` | a link → the page's text, PDFs too | `domains`, `max_chars`, `types: [pdf]` |
| `read_file` | a file the run was given with `--file` → its text | `max_chars`, `types: [pdf]` |
| `run_code` | Python → its output and errors, in a sandbox | `network: true` (off by default), `paths: [folder]` to read — the code finds it at `/package/<folder>` |
| `read_email` | an email's id → its sender, recipients, date, subject and text, from a folder of `.eml` files in the package | `mailbox: <folder>` (`mailbox` if not written), `max_chars`, `only_input: <input>` (hands over only the email this run was given in that input) |
| `save_draft` | an email's id and a reply → the reply saved in the run's `work/outbox/`, never sent; it answers only the email's sender | `mailbox: <folder>`, `max_chars`, `reply_only: false` (lets a draft name any address) |
| `about_now` | nothing → today's date, the day of the week, the time and the time zone; prompts say to ask the clock, there is no `{{today}}` | `timezone: <zone>` (the computer's if not written, such as `America/Chicago`), `fixed: <date and time>` (always tells that one moment, for tests and experiments) |

  Every tool also understands `calls_per_turn` (5 if not written),
  `calls_per_run` and `timeout` (seconds). Any other limit is an error.
- **A connection's tool** is written `connection.tool`, such as
  `gmail.search_threads` or `gcal.list_events`: one tool of an MCP server
  the person has connected on their computer (`teamrunner connect gmail`).
  It takes the general limits and `arguments: [name, ...]`, the only
  arguments passed on; use it on any tool that writes, so a draft cannot
  gain a `bcc` (`gmail.create_draft: {arguments: [to, subject, body,
  replyToMessageId]}`). Never name a tool that sends, replies, forwards or
  deletes. Gmail's tools: `search_threads`, `get_thread`, `list_drafts`,
  `create_draft`; Calendar's read tools: `list_events`, `get_event`,
  `search_events`.
- **Members use a toolkeeper during their own turn,** as often as their
  limits allow, if they choose to. Say in a member's instructions when it
  should ask ("verify claims by searching the web — ask the web toolkeeper").
- To make a member **always** ask, put the toolkeeper in the flow right after
  it: `judge:research -> web -> judge:verdict`. The member must end its turn
  with a request; the reply goes to that member alone, which reads it at its
  next step. A turn that ends with such a request gives no typed answers.

### `chair.md`: who acts when

Without `chair.md`, members take one turn each in filename order (use `01_`,
`02_` prefixes to set it), and toolkeepers take no turns. With it, its text
is the flow — no `---` block, `#` for notes:

```
# Three rounds; each speech is fact-checked; then the judge decides.

rounds(*3) -> judge

rounds = for_turn -> against_turn

for_turn = for -> fact_checker
           fact_checker --fail--> for
           fact_checker --pass,*3--> done

against_turn = against -> fact_checker
           fact_checker --fail--> against
           fact_checker --pass,*3--> done
```

- `a -> b -> c` — one after another. A line starting with an arrow
  continues the line above.
- `name:stage` — a turn with a stage, which the member is told.
- `name(*3)` — exactly three times, a member or a block.
- `block = ...` — a named block. A line of steps without a name is the
  main flow.
- **Every line stands on its own.** Order and indentation are for the
  reader: the main flow may come before or after its blocks.
- Lines join where one ends and the next begins: `a -> b` and `b -> c` are
  `a -> b -> c`. A step goes on to one next step; to branch, decide.
- A decision on its own line belongs wherever its decider takes a turn. If
  the decider takes turns in several blocks (one fact checker in two), it
  belongs with the nearest line above that holds the decider.
- A labelled arrow may sit inside a line of steps:
  `for -> fact_checker --pass,*3--> done`, plus `fact_checker --fail--> for`
  for the other option.
- A member may take several turns in one line; where a line joins at, or a
  decision names, such a member, give each turn a stage.
- `decider --option--> step` — a **decision**. The decider is a member with
  a choice in its `output:`; each option needs exactly one arrow. The arrow
  may point to a step in the same block, to `done` (end this block; at the
  top, end the run) or to `stop` (end the run now).
- **A loop must be counted.** An arrow back to the decider or an earlier
  step is a loop, and some arrow from the same decider must carry `*N`:
  `--pass,*3-->` means "on pass, or the third time" — the third time, a
  choice that would loop is overridden. `--*10--> stop` alone works too.
  The count starts afresh each time its block runs.
- A member that decides cannot also be the one who must ask a toolkeeper
  step; give it a separate turn (`fact_checker:ask -> web -> ...`).

### Models

- `model: provider/name` — `openai/gpt-6-luna`, `anthropic/claude-sonnet-5-5`,
  `gemini/gemini-pro-latest`, `ollama/gpt-oss:20b` (a local model; smaller ones often
  fail at typed answers and at asking toolkeepers).
- Or a profile: `model: careful.yaml`, a file in `models/` at the top of the
  package holding a model and its settings:

```yaml
name: openai/gpt-6-luna
params:
  reasoning_effort: high
```

  A member's own `params` override the profile's, setting by setting.
- Backups: `model:` or `default_model:` may name several, separated by
  commas, in order of preference (`openai/gpt-6-luna, anthropic/claude-sonnet-5-5`).
  The first one available runs, and the run says so. A profile's own `name:`
  names one model; to have a backup with settings, list several profiles.
- Use the model the person asked for. If they named none, use one model for
  the whole team through `default_model:` in `team.yaml`, and say which. Add
  backups only when the person asks for them.

## Not yet in TeamRunner

Do not write these; `validate` rejects them as arriving in a later version:
a team inside a team (a subfolder with `team.yaml`), `manager.md`, a rules
chair (`kind: rules`), `whiteboard.yaml` or `{{whiteboard.…}}`, `reads:` /
`writes:`, parallel steps `[a, b]`, loops that leave on a condition
(`name(deal is agreed, *12)`), `kind: human`, `kind: announcer`, custom
tools or a `tools/` folder. If the job needs one, build the closest thing
TeamRunner allows and tell the person what is missing.
