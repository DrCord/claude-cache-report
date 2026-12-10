set windows-shell := ["powershell.exe", "-NoLogo", "-Command"]

# Lint, format check and tests
check:
    uv run ruff check .
    uv run ruff format --check .
    uv run pytest

# Run the tool from the working copy (pass flags after `report`)
report *ARGS:
    uv run claude-cache-report {{ARGS}}

# Install the working copy as the `claude-cache-report` command
install:
    uv tool install --force --reinstall .
