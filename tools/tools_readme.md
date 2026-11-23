# Developer tools

The example paths below are relative to the repository root. Generated files stay outside Git.

| Module | Summary |
| --- | --- |
| `compare_sites.py` | Captures browser observations and screenshots, compares pages with saved references, and reports differences for review. Some modes contact websites and write files. |
| [count_profiles_and_affiliated_organizations.py](count_profiles_and_affiliated_organizations.py) | Counts searchable Researchers@Brown person profiles and the distinct organizations listed as affiliations. Alternate names for one organization count once. |
| `__init__.py` | Marks this directory as an importable Python package for the comparison tool and its tests. |

[Browser comparison](../docs/browser_comparison.md) gives commands and limits. Retired capture/validator modules are preserved in [conversion history](../historical_conversion_info/code/README.md).

## Profile and organization counts

You can run this script from any directory by passing its path to `uv run`.

```sh
uv run tools/count_profiles_and_affiliated_organizations.py
```

The script reads the public site one request at a time, pausing three seconds before each request. It prints a dated summary by organization type. Add `--list` to include the organization names under each type. VIVO groups centers, programs, and institutes in one category.
