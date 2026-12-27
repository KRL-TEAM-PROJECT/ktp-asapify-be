"""Offline HSD lifetime regressions for the versions pinned in requirements-api.txt."""
import bz2
import gc
import tempfile
import weakref
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

from asapify_engine import satellites as sat
from asapify_engine.regions import load_regions

HIMA = sat.SATELLITES["himawari9"]
SLOT = datetime(2026, 10, 11, 18, 10, tzinfo=timezone.utc)


def _segment(band, segment):
    """Build a synthetic 2 km thermal segment using the installed reader's binary field definitions."""
    from satpy.readers import ahi_hsd

    names = ("BASIC", "DATA", "PROJ", "NAV", "CAL", "INTER_CALIBRATION", "SEGMENT",
             "NAVIGATION_CORRECTION", "OBSERVATION_TIME", "ERROR")
    blocks = [np.zeros(1, getattr(ahi_hsd, f"_{name}_INFO_TYPE")) for name in names]
    blocks.append(np.zeros(1, ahi_hsd._SPARE_TYPE))
    ir = np.zeros(1, ahi_hsd._IRCAL_INFO_TYPE)
    for i, block in enumerate(blocks, 1):
        block["hblock_number"] = i
        block["blocklength"] = block.nbytes + (ir.nbytes if i == 5 else 40 if 8 <= i <= 10 else 0)

    def fill(block, **fields):
        for name, value in fields.items():
            block[name] = value

    day = (SLOT - datetime(1858, 11, 17, tzinfo=timezone.utc)).total_seconds() / 86400
    fill(blocks[0], total_number_of_hblocks=11, satellite="Himawari-9", observation_area="FLDK",
         observation_timeline=1810, observation_start_time=day, observation_end_time=day + 9 / 1440,
         total_header_length=sum(int(b["blocklength"][0]) for b in blocks), total_data_length=550 * 5500 * 2)
    fill(blocks[1], number_of_bits_per_pixel=16, number_of_columns=5500, number_of_lines=550)
    fill(blocks[2], sub_lon=140.7, CFAC=20466275, LFAC=20466275, COFF=2750.5, LOFF=2750.5,
         distance_from_earth_center=42164., earth_equatorial_radius=6378.137, earth_polar_radius=6356.7523)
    fill(blocks[3], SSP_longitude=140.7, nadir_longitude=140.7, distance_earth_center_to_satellite=42164.)
    fill(blocks[4], band_number=band, central_wave_length=3.9 if band == 7 else 10.4,
         valid_number_of_bits_per_pixel=13, count_value_error_pixels=65535, count_value_outside_scan_pixels=65534,
         gain_count2rad_conversion=0.00021 if band == 7 else 0.00325)
    fill(ir, c1_rad2tb_conversion=1, speed_of_light=299792458., planck_constant=6.62607015e-34,
         boltzmann_constant=1.380649e-23)
    fill(blocks[6], total_number_of_segments=10, segment_sequence_number=segment,
         first_line_number_of_image_segment=(segment - 1) * 550 + 1)
    header = b"".join(b.tobytes() + (ir.tobytes() if i == 5 else bytes(40) if 8 <= i <= 10 else b"")
                      for i, b in enumerate(blocks, 1))
    return header + np.full((550, 5500), 3000, dtype="<u2").tobytes()


def test_repeated_slots_release_real_ahi_files_and_handlers(tmp_path, monkeypatch):
    import dask
    dask.config.set({"array.chunk-size": sat.DASK_CHUNK})
    from satpy.readers.ahi_hsd import AHIHSDFileHandler

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(sat, "_windows", {})
    original = AHIHSDFileHandler.__init__
    refs, names = [], []

    def track(handler, *args, **kwargs):
        original(handler, *args, **kwargs)
        refs.append(weakref.ref(handler))
        names.append(Path(handler.filename))
        assert not handler.is_zipped

    monkeypatch.setattr(AHIHSDFileHandler, "__init__", track)
    paths = [tmp_path / Path(url).name for url in HIMA.urls(SLOT)]
    for path, (band, seg) in zip(paths, [(7, 5), (7, 6), (13, 5), (13, 6)], strict=True):
        path.write_bytes(bz2.compress(_segment(band, seg), compresslevel=1))
    regions = load_regions()
    for cycle in (1, 2):
        result = sat.read_slot(HIMA, paths, regions)
        assert len(result) == len(regions) == 65
        assert all(v.n_clear > 0 and v.n_hot == 0 for v in result.values())
        gc.collect()
        assert len(refs) == 4 * cycle and all(ref() is None for ref in refs)
        assert not any(p.exists() for p in names)
        assert set(tmp_path.iterdir()) == set(paths)


@pytest.mark.parametrize("failure", ["truncated", "load", "compute"])
def test_failed_decode_removes_only_its_own_files(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    raw = tmp_path / "first.DAT"
    raw.write_bytes(b"original")
    archive = tmp_path / "second.DAT.bz2"
    data = bz2.compress(b"second")
    archive.write_bytes(data[:-4] if failure == "truncated" else data)

    def load(satellite, paths):
        assert paths[0] == raw and paths[1].read_bytes() == b"second"
        if failure == "load":
            raise ValueError("load failed")
        return paths

    def score(satellite, paths, *args):
        assert paths[1].exists() and paths[1].name == "second.DAT"
        raise ValueError("compute failed")

    monkeypatch.setattr(sat, "_load_hsd", load)
    monkeypatch.setattr(sat, "_score_bands", score)
    with pytest.raises(EOFError if failure == "truncated" else ValueError):
        sat.read_slot(HIMA, [raw, archive], ())
    assert set(tmp_path.iterdir()) == {raw, archive}
    assert raw.read_bytes() == b"original" and archive.read_bytes() == (data[:-4] if failure == "truncated" else data)


def test_overlapping_slots_with_the_same_file_name_are_independent(tmp_path, monkeypatch):
    path = tmp_path / "one.DAT.bz2"
    path.write_bytes(bz2.compress(b"one"))
    monkeypatch.setattr(sat, "_load_hsd", lambda satellite, paths: paths)
    with sat._bands(HIMA, [path]) as first:
        with sat._bands(HIMA, [path]) as second:
            assert first[0] != second[0] and first[0].read_bytes() == second[0].read_bytes()
        assert first[0].is_file() and not second[0].exists()
    assert not first[0].exists() and path.exists()
