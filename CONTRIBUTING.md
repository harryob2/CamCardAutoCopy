# Contributing

Thanks for contributing to this project.

## Before You Start

- Only test against cards/systems you are explicitly authorized to assess.
- Keep changes small and focused.
- Prefer maintainability over cleverness.

## Development Flow

1. Create a branch from `main`.
2. Make your changes.
3. Run tests:

```bash
cd <repo-root>
/usr/bin/python3 -m unittest -v test_pm3_capture_web_gui.py
```

4. Update `README.md` when behavior or interfaces change.
5. Open a pull request with a concise summary and validation notes.

## Coding Guidelines

- Keep UI and backend concerns separated.
- Emit clear stage/log/error events for long-running operations.
- Avoid introducing hidden global state.
- Prefer explicit config over magic defaults.

## Security Notes

- Do not include real credentials or sensitive dumps in commits.
- Treat generated artifacts in `card copies/` as sensitive lab output.
- Document any operational safety constraints when changing hardware flows.
