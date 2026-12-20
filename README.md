# claude-cache-report

Reports how your Claude Code sessions spend tokens on prompt caching, compaction and long
context, from the transcripts Claude Code keeps in `~/.claude/projects`. Nothing leaves your
machine. The tool downloads current model prices once a day and the Plotly charting library
once, and caches both.

It answers:

- What is my cache hit ratio, and how much do I spend on cache writes versus reads?
- Would a 1-hour prompt cache TTL have saved me money? Every request is replayed under both
  TTLs, with main threads and sub-agents kept separate (sub-agent TTL is its own setting).
- How often do I come back to a session after 5-60 minutes (a 1-hour TTL keeps the cache) or
  after more than an hour (only idle compaction helps)?
- Where do I compact: manually, while idle, or because the context filled up?
- How much of my spend is in the dumb zone, i.e. requests with more than 400k tokens of context?

## Status and caveats

This is an independent tool, not an official Anthropic project. It reads Claude Code's
transcript files, whose format is undocumented and can change between Claude Code versions. If
a new version breaks parsing or the numbers look off, please open an issue. All dollar figures
are estimates at list price, and the regional-pricing markup is an approximation.

## Run it

No install needed (works on Windows, macOS and Linux; needs [uv](https://docs.astral.sh/uv/)):

```sh
uvx --from git+https://github.com/DrCord/claude-cache-report.git claude-cache-report
```

Or install it as a command:

```sh
uv tool install git+https://github.com/DrCord/claude-cache-report.git
claude-cache-report
```

If you have an SSH key set up, use `git+ssh://git@github.com/DrCord/claude-cache-report.git`
in place of the HTTPS URL.

`pipx install` and plain `pip install` work too; there are no runtime dependencies.

## Usage

```
claude-cache-report                  # everything on disk: print a summary, open the HTML report
claude-cache-report --since 30d      # last 30 days (or --since 2026-11-01)
claude-cache-report --dumb-zone 300k # change the dumb-zone threshold (default 400k)
claude-cache-report --region us-east5 # Vertex AI region for pricing (default: global)
claude-cache-report --no-open        # write the report but don't open it
claude-cache-report -o report.html   # write the report to a file instead of opening it
claude-cache-report --json           # report data as JSON, no HTML
```

Prices come from [LiteLLM's public price list](https://github.com/BerriAI/litellm), cached for a
day in `~/.cache/claude-cache-report`. Dollar figures are estimates at list price, not your
bill. Non-global Vertex regions add a 10% markup, which is an approximation.

The HTML report is a single file. After the first run has cached Plotly, its charts also work
offline, and the file previews fine when shared in Slack.

## How the numbers are computed

- A request's context is `input + cache read + cache write` tokens. Claude Code logs one record
  per content block, so records are merged by message id.
- TTL replay: within one thread (a main session, or one sub-agent), a request reuses the
  previous request's cached prefix only if it arrived within the TTL and no compaction came
  between. Everything else is a cache write, priced at the 5-minute or 1-hour write rate. Hits
  refresh the TTL. This is a model; it ignores cache breaks caused by edited prompts or tools.
- Compactions: `manual` and `auto` come from the transcript's compaction trigger. Ones logged
  with "Compacted while idle" are `idle`. `auto` therefore means the context filled up.
- Forked or resumed sessions copy their parent's history into a new transcript file. Requests
  and compactions in that copied history are counted once.
- Models with a long-context price tier (for example above 200k tokens) are priced at that
  tier for the whole request.

## Development

Requires [uv](https://docs.astral.sh/uv/) and [just](https://github.com/casey/just).

```sh
just check     # ruff + tests
just report    # run from the working copy (flags pass through: just report --since 7d)
just install   # install the working copy as the claude-cache-report command
```

## License

[MIT](LICENSE)
