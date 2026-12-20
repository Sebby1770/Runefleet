# Moving from AetherAgents to Runefleet

Runefleet 0.11.0 includes the original Python package and command. Existing
Python factories, SDK integrations and CI commands can keep using
`aetheragents` while you update each project.

## Install from source

Point an existing checkout at the renamed repository if its remote is named
`origin` and points to Sebby1770's upstream repository.

```sh
git remote set-url origin https://github.com/Sebby1770/Runefleet.git
git switch main
git pull --ff-only origin main
```

With the new code checked out, use a fresh Python 3.10+ virtual environment.
For Studio and the SDK, run these commands from the repository root.

```sh
python -m venv "$HOME/.venvs/runefleet"
source "$HOME/.venvs/runefleet/bin/activate"
python -m pip install -e '.[server]'
runefleet version
runefleet studio
```

For the SDK alone, use `python -m pip install -e .`. Select any additional
provider extras you used previously. Studio listens on
[localhost](http://127.0.0.1:8000/studio/).

If you reuse an environment, uninstall the previous distribution with
`python -m pip uninstall aetheragents` **before** installing Runefleet.
Both distributions own the same compatibility package and console script.
Update dependencies in your own project to use the Runefleet distribution.
Package managers still treat the two distribution names as separate projects.

## Update at your own pace

| Existing | Runefleet |
| --- | --- |
| `from aetheragents import Agent, MockProvider` | `from runefleet import Agent, MockProvider` |
| `from aetheragents import AetherError` | `from runefleet import RunefleetError` |
| `from aetheragents.blueprints import build_blueprint` | `from runefleet.blueprints import build_blueprint` |
| `aetheragents run "Hello"` | `runefleet run "Hello"` |
| `python -m aetheragents.studio` | `runefleet studio` |
| `python -m aetheragents.workflow_tests flow.json suite.json` | `runefleet workflow-tests flow.json suite.json` |
| `python -m aetheragents.release_eval --gate` | `runefleet release-eval --gate` |

The two SDKs share class identities, exception handlers and process-wide
settings. Use `runefleet` for the public API. Keep imports of internal
implementation modules under `aetheragents`. If console scripts are missing
from your shell's search path, use `python -m runefleet` with the same arguments.

## Keep your workspace

Stop your previous Studio process before starting the new one. If you use
`--database`, `--identities`, `--workspace`, `--agent-file` or `--workflow-file`,
pass the same options as before.

- The default database remains `~/.local/share/aetheragents/studio.sqlite3`
  or `team.sqlite3` in the same directory when using `--identities`.
- Existing sessions, checkpoints, workflow definitions and test suite exports
  keep their formats. Use the same graph and prompt to resume a checkpoint.
- Keep your `AETHER_*` configuration keys, provider credentials and workspace
  identity mappings. The default tracing service name remains `aetheragents`
  so historical traces stay together.
