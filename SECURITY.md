# Security

## Reporting a problem

Please report security problems privately, by email to
**security@teamrunner.ai**, not in a public issue. Say what you found, how to
reproduce it, and which version (`teamrunner --version`). You will hear back
within a week.

TeamRunner is an early release (0.0.x): fixes go into the next version, and
only the latest version is supported.

## What TeamRunner protects, and how

**Your API keys.** Keys live in `~/.teamrunner/.env`, with access restricted
to your user account, outside every team; TeamRunner creates the file readable
only by you (on Windows, the profile folder's own permissions do that). TeamRunner does not deliberately
record configured key values: `record.json` (`run.json` in older folders) records
only where each key came from, and an error a provider sends back is recorded
with any key in it replaced by `[key hidden]`. Inputs, prompts and tool results are logged, so
secrets pasted into them can still appear in run folders. `validate` and `run` refuse a team, and
`experiment` refuses an experiment, whose text files contain something that looks like a key
(`runs/` and hidden files are not searched). The sandbox is not given the host environment. Do not grant toolkeepers
access to your key file or other secret-bearing folders.

**Links out of a team.** A team's folder can hold links (symbolic links) that lead anywhere on your computer. TeamRunner does not follow a link that leaves the team's package unless you give `--follow-links`, and even then only into your teamrunner workspace, never into a `runs/` folder or to a `.env` file, and not at all with no workspace or one at or above your home folder. Without it, `validate`, `run`, `experiment`, `explain` and the browser page stop before reading a file, listing each link. TeamRunner never writes an id into a file outside the package, and the temporary files it uses to add an id or to gather a link are new files with random names, so a link left waiting in the folder is never written through. `teamrunner gather` asks before copying each link in, copies only `.md` and `.yaml` files, and checks what it copied for keys.

**`run_code`, the sandbox.** Python runs in WebAssembly (Pyodide), inside
Deno, as a separate process. Before the code starts, Deno gives up reading
and writing files, the environment, and starting programs; the internet too,
unless the toolkeeper says `network: true`. Even then the code has no network
of its own: its requests are handed to TeamRunner, which makes them with
`read_page`'s rule and never reaches this computer, your local network (IPv6
included) or a cloud machine's metadata service. The code works on its own copy of
files in memory: only the folders the toolkeeper lists in `paths`, and the
run's work folder, are copied in, and only what is in the work folder when
the code ends is copied back. A toolkeeper's `timeout` stops the code.

**`read_page`.** It reads `http` and `https` links only, and refuses any
address on your computer, your local network, or a cloud machine's metadata
service — checked before every request, redirects included. A toolkeeper's
`domains` limits it to the sites you name; pages over 25 MB are refused.

**`read_file`.** It reads only the files the run was given with `--file`.

**Connections (MCP servers, such as Gmail).** A team names a connection's tool
(`gmail.create_draft`); what `gmail` is, and where it is, comes only from
`~/.teamrunner/settings.yaml` on your computer, never from a team. Sign-ins,
your Google client among them, are kept in `~/.teamrunner/sign-ins/`, readable
only by you, and are never written into a run. For Google, TeamRunner asks to
read mail, write drafts and read calendar events. Google's permission to write
drafts also lets a program send mail, so a Gmail sign-in can send: see Known
limits. A toolkeeper holds one tool
of a server, so the team is never shown its others, and `arguments:` lists the
only arguments passed on: a request with any other is refused and logged. When
Google asks you to approve a call, TeamRunner shows you its question and never
answers it for you; with nobody there to answer, the call is refused.

**Toolkeepers.** Agents never hold tools. Every tool call goes through a
toolkeeper, which checks the asker against its access list and enforces its
limits; every call, allowed or refused, is logged.

## Known limits

- **A team you did not write can tell its models anything, and choose
  their tools.** Read a team before you run it, as you would a script:
  `teamrunner explain` shows who may use which tool, on what terms. A team's
  files can choose the models your keys pay for and grant tools; from the
  command line, `run_code`'s `paths` and an email toolkeeper's `mailbox` may
  name folders anywhere on your computer, and a `run_code` toolkeeper with
  both `paths` and `network: true` lets code read those folders and send what
  it reads anywhere. The browser page refuses folders outside the one it
  opened. A team's files cannot change where your keys are sent (`params:`
  take model settings only), write outside the team and its runs, reach
  local services from the sandbox, or run programs on your computer.
- **A Gmail sign-in can send mail as you.** Google's permission to write
  drafts (`gmail.compose`) also allows sending, and Gmail's server has tools
  that send: `send_message`, `reply` and `forward`. A team whose toolkeeper
  names one of them can send mail from your account, and Google does not
  always ask you first. No example that ships with TeamRunner names one;
  read a team's toolkeepers (`teamrunner explain`) before you run it.
- **Pages, emails, calendar events and search results can carry instructions** aimed at the models
  reading them (prompt injection). The toolkeepers' limits bound what a
  misled model can do; they cannot stop it from being misled.
- **`read_page`, and `run_code` with `network: true`, check an address when
  they look it up**, and the connection looks it up again; a site that changes
  its address in between (DNS rebinding) could reach a local address.
- **Exported tables hold what the models wrote.** A text cell that Excel
  would run as a formula is written with a `'` in front; open the tables in
  R or pandas, or in Excel with Data → From Text/CSV.
- **Hosted model requests leave your machine.** They go to your configured
  endpoint, or, for the sponsored demo, through the Serenity Partners LLC
  gateway to the demo's model provider (currently Anthropic). The gateway keeps
  IP-based quota counters. Do not send private or sensitive data to the demo.
  See [LEGAL.md](LEGAL.md) and the README data disclosures.
- **Budget checks do not cap provider billing.** All monetary costs are
  estimates; actual charges can exceed estimates or configured budgets.
  Monitor your provider account and its spending controls. See [LEGAL.md](LEGAL.md).
