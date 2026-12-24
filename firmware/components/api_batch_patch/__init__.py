"""ESPHome component that builds the firmware with the reviewed correction of ESPHome's native API.

ESPHome copies its own sources into the build folder, and then the files that a component registers with
add_extra_build_file. So the corrected files stand there before anything compiles, with either toolchain. The
correction itself, the ESPHome release it is made for and all hashes are in patch.py.
"""

import logging
from pathlib import Path

import esphome
import esphome.config_validation as cv
from esphome.components.esp32 import add_extra_build_file
from esphome.const import __version__
from esphome.core import CORE, EsphomeError

from . import patch

_LOGGER = logging.getLogger(__name__)

DEPENDENCIES = ["api", "esp32"]
CONFIG_SCHEMA = cv.Schema({})


async def to_code(config):
    try:
        corrected = patch.corrected_sources(Path(esphome.__file__).parent, __version__)
    except ValueError as error:
        raise EsphomeError(str(error)) from error
    for name, data in corrected.items():
        path = CORE.relative_internal_path("api_batch_patch", name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if not add_extra_build_file(f"src/esphome/{name}", path):
            raise EsphomeError(f"another component replaces {name} too")
    # Every build's log shows the correction it was made with; the release builder requires the line.
    _LOGGER.info("Verified Verdify fallible DeferredBatch/overflow patch for ESPHome%s", __version__)
