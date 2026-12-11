# Qc

Chimera controller for quick image quality control with SExtractor

This is a plugin for the [Chimera observatory control system](https://github.com/astroufsc/chimera).

## Installation

The plugin is not on PyPI; install it from source:

```bash
pip install -U git+https://github.com/astroufsc/chimera-qc.git
```

## Configuration Example

Add the following to your `chimera.config` file:




```yaml
controllers:
    - name: qc
      type: QualityControl
      camera: /Camera/0
      database: ~/.chimera/image_statistics.db  # default
      sex_params: ~/.chimera/sextractor.json  # optional
      max_stars_catalog: 100
```

Runs SExtractor on every OBJECT frame taken with the shutter open and stores
its mean FWHM and background (from unflagged point sources), plus a catalog of
the brightest stars, in the `database` sqlite file. The filter is read from the
frame's `FILTER` card, which core writes from the filter wheel; frames without
one are filed under `CLEAR`. A frame saved on another machine is downloaded
from the image server; one that is neither local nor served is skipped with a
warning. `image_statistics(minutes)` returns, per filter observed in that
window, the `date_obs` (ISO 8601, UTC), `fwhm` (pixels) and `background` of
each frame. Requires SExtractor (`sex`, `sextractor` or `source-extractor`).


## Development

### Setup Development Environment

```bash
# Clone the repository
git clone https://github.com/astroufsc/chimera-qc.git
cd chimera-qc

# Install dependencies
uv sync

# Install pre-commit hooks
uv run pre-commit install --install-hooks
```

### Running Tests

```bash
uv run pytest
```

Tests that run SExtractor are skipped when no SExtractor binary is found.

### Code Quality

This project uses:
- [Ruff](https://docs.astral.sh/ruff/) for linting and formatting
- [pre-commit](https://pre-commit.com/) for automated checks

```bash
# Run linter
uv run ruff check

# Run formatter
uv run ruff format

# Run all pre-commit hooks
uv run pre-commit run --all-files
```

## License

GPL-2.0-or-later

## Contact

For more information, contact us on chimera's discussion list:
https://groups.google.com/forum/#!forum/chimera-discuss

Bug reports and patches are welcome and can be sent over our GitHub page:
https://github.com/astroufsc/chimera-qc
