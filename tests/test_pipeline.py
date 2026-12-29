import csv
import hashlib
import json
from pathlib import Path

import pytest

from sensor_align import align_csv
from sensor_align.__main__ import main

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def rows(path="aligned.csv"):
    with Path(path).open(newline="", encoding="utf-8") as source:
        return list(csv.DictReader(source))


def test_example_cli_and_report():
    command = [str(EXAMPLES / f"{key}.csv") for key in ("probe", "valve", "flow")]
    command += ["--step", "1", "--method-for", "valve=previous", "--status"]
    assert main(command) == 0
    aligned = rows()
    assert len(aligned) == 11
    assert aligned[0]["flow"] == "" and aligned[0]["flow_status"] == "outside"
    assert aligned[3]["probe"] == "90.0" and aligned[3]["flow_status"] == "gap"
    assert aligned[6]["valve"] == "1.0" and aligned[6]["valve_status"] == "previous"
    assert aligned[7]["valve"] == "0.0" and aligned[7]["valve_status"] == "exact"
    assert float(aligned[9]["flow"]) == pytest.approx(18)
    report = json.loads(Path("report.json").read_text())
    assert report["reference"] == "probe"
    sensors = report["sensors"]
    assert [event["timestamp"] for event in sensors["probe"]["outliers"]] == ["3"]
    assert sensors["valve"]["outliers"] == []
    assert sensors["valve"]["clock"]["drift_ppm"] == 200
    assert sensors["valve"]["clock"]["inliers"] == 5
    assert sensors["flow"]["gaps"] == [{"start": "2", "end": "8", "duration": "6"}]
    assert sensors["flow"]["counts"]["gap"] == 5
    for key, sensor in sensors.items():
        counts = sensor["counts"]
        assert sum(counts.values()) == len(aligned)
        for status, count in counts.items():
            assert count == sum(row[f"{key}_status"] == status for row in aligned)
    assert aligned == rows(EXAMPLES / "aligned.csv")
    csv_data = Path("aligned.csv").read_bytes()
    assert csv_data == (EXAMPLES / "aligned.csv").read_bytes()
    assert report["csv"] == {"bytes": len(csv_data), "sha256": hashlib.sha256(csv_data).hexdigest()}
    assert report == json.loads((EXAMPLES / "report.json").read_text())


def test_irregular_bounds_decimal_timeline_and_intersection(write_csv):
    a = write_csv("wide", "0,0\n0.5,5")
    b = write_csv("narrow", "0.1,1\n0.41,4.1")
    report = align_csv({"a": a, "b": b}, step="0.1", span="intersection")
    assert report["timeline"] == {
        "span": "intersection",
        "start": "0.1",
        "end": "0.41",
        "last": "0.4",
        "step": "0.1",
        "rows": 4,
    }
    assert [r["timestamp"] for r in rows()] == ["0.1", "0.2", "0.3", "0.4"]
    assert [float(r["a"]) for r in rows()] == pytest.approx([1, 2, 3, 4])
    assert report["sensors"]["b"]["clock"]["status"] == "insufficient_evidence"
    assert report == json.loads(Path("report.json").read_text())


def test_nondefault_reference_and_gap_check_after_correction(write_csv):
    header = "timestamp,value,sync"
    sensor = write_csv("sensor", "4,0,a\n6.0002,4,b", header)
    ref = write_csv("ref", "0,1,a\n2,1,b", header)
    files = {"sensor": sensor, "ref": ref}
    report = align_csv(files, step="1", reference="ref", max_gap="1", gap_for={"sensor": "2"})
    assert rows()[1] == {"timestamp": "1", "sensor": "2.0", "ref": ""}
    assert report["sensors"]["sensor"]["gaps"] == []
    preview = align_csv(files, step="1", reference="ref", max_gap="2", clock="report")
    assert preview["timeline"]["end"] == "6.0002"
    assert preview["sensors"]["sensor"]["gaps"][0]["duration"] == "2.0002"


def test_gap_detected_even_between_coarse_grid_ticks(write_csv):
    path = write_csv("s", "0,0\n1,2\n9,7\n10,9")
    result = align_csv({"s": path}, step="10")["sensors"]["s"]
    assert result["counts"]["gap"] == 0
    assert result["gaps"] == [{"start": "1", "end": "9", "duration": "8"}]
    unblocked = align_csv({"s": path}, step="5", max_gap="none")["sensors"]["s"]
    assert unblocked["gaps"] == [] and rows()[1]["s"] == "4.5"


def test_cli_custom_headers_units_bounds_and_files(write_csv, capsys):
    write_csv("log", "0,7,abc\n2,9,xyz", "\ufeff t , readout , other")
    status = main(
        [
            "x=log.csv",
            "--step",
            ".001",
            "--time-unit",
            "ms",
            "--time-column",
            "t",
            "--value-column",
            "readout",
            "--start",
            "-0.001",
            "--end",
            "1970-01-01T00:00:00.003Z",
            "--method",
            "nearest",
            "--output",
            "out.csv",
            "--report",
            "out.json",
        ]
    )
    assert status == 0
    assert [r["x"] for r in rows("out.csv")] == ["", "7.0", "7.0", "9.0", ""]
    assert json.loads(Path("out.json").read_text())["timeline"]["rows"] == 5
    assert "5 rows" in capsys.readouterr().out


def test_cleaning_last_valid_duplicate_wins(write_csv):
    path = write_csv("in", "1,3\n0,2\n1,8\n1,NaN\n\n9,inf\n??,6\n2,4,7\n2,")
    info = align_csv({"c": path}, step="1")["sensors"]["c"]["input"]
    assert info["rows"] == 8 and info["samples"] == 2
    assert [i["line"] for i in info["invalid"]] == [5, 7, 8, 9, 10]
    assert info["backward"] == [{"line": 3, "timestamp": "0", "previous": "1"}]
    assert info["duplicate"] == [{"line": 4, "timestamp": "1", "replaced_line": 2}]
    assert [r["c"] for r in rows()] == ["2.0", "8.0"]


@pytest.mark.parametrize("data", ["1,NaN", "2,4\n1,3", "3,4\n3,2"])
def test_strict_rejects_bad_rows(write_csv, data):
    with pytest.raises(ValueError, match="line"):
        align_csv({"s": write_csv("data", data)}, step="1", strict=True)


@pytest.mark.parametrize(
    ("header", "data"),
    [
        ("time,value", "1,2"),
        ("timestamp,value,value", "1,2,3"),
        ("timestamp,value", ""),
        ("timestamp,value", "1,nan"),
        ("timestamp,value,sync", "0,8,repeated\n1,8,repeated"),
    ],
)
def test_invalid_file_fails(write_csv, header, data):
    with pytest.raises(ValueError):
        align_csv({"s": write_csv("s", data, header)}, step="1")


@pytest.mark.parametrize(
    "args",
    [
        ["--step", "0"],
        ["--step", "NaN"],
        ["--step", ".0000000001"],
        ["--max-gap", "-1"],
        ["--max-rows", "1"],
        ["--window", "6"],
        ["--threshold", "inf"],
        ["--start", "10"],
        ["--method-for", "z=previous"],
        ["--method-for", "x=unknown"],
        ["--gap-for", "x=0"],
        ["--reference", "unknown"],
        ["--clock", "off", "--signal-lag", "1"],
        ["x=data.csv"],
        ["--output", "data.csv"],
        ["--report", "data.csv"],
        ["--report", "aligned.csv"],
    ],
)
def test_cli_errors_preserve_files(write_csv, capsys, args):
    path = write_csv("data", "0,2\n1,3")
    Path("aligned.csv").write_text("old data")
    Path("report.json").write_text("old report")
    with pytest.raises(SystemExit) as error:
        main(["x=data.csv", "--step", "1", *args])
    assert error.value.code == 2
    assert "error" in capsys.readouterr().err
    assert path.read_text() == "timestamp,value\n0,2\n1,3\n"
    assert Path("aligned.csv").read_text() == "old data"
    assert Path("report.json").read_text() == "old report"


def test_disjoint_and_single_tick_intersections(write_csv):
    a = write_csv("a", "0,0\n1,1")
    b = write_csv("b", "1,2\n2,3")
    c = write_csv("c", "2,4")
    align_csv({"a": a, "b": b}, step="1", span="intersection")
    assert rows() == [{"timestamp": "1", "a": "1.0", "b": "2.0"}]
    with pytest.raises(ValueError, match="empty timeline"):
        align_csv({"a": a, "c": c}, step="1", span="intersection")


def test_unwritable_report_does_not_publish_staged_data(write_csv):
    path = write_csv("source", "1,2")
    with pytest.raises(FileNotFoundError):
        align_csv({"s": path}, step="1", report="absent/report.json")
    assert list(Path(".").iterdir()) == [path]


def test_new_csv_with_preexisting_report(write_csv):
    path = write_csv("source", "1,2")
    Path("report.json").write_text("old report")
    result = align_csv({"s": path}, step="1")
    assert rows() == [{"timestamp": "1", "s": "2.0"}]
    assert json.loads(Path("report.json").read_text()) == result


def test_api_numeric_durations_and_bounds(write_csv):
    path = write_csv("source", "0,1\n1,2")
    result = align_csv({"s": path}, step=0.25, start=0.5, end=1, gap_for={"s": 1})
    assert rows()[0] == {"timestamp": "0.5", "s": "1.5"}
    assert result["sensors"]["s"]["max_gap"] == "1"


def test_input_hard_link_is_not_an_output(write_csv):
    path = write_csv("source", "1,2")
    Path("alias.csv").hardlink_to(path)
    with pytest.raises(ValueError, match="distinct"):
        align_csv({"s": path}, step="1", output="alias.csv")
    assert Path("alias.csv").samefile(path)


@pytest.mark.parametrize("mode", ["correct", "report"])
def test_reversed_sync_id_preserves_union_and_warns(write_csv, capsys, mode):
    header = "timestamp,value,sync"
    write_csv("r", "0,0,a\n1,1,b\n2,2,c\n3,3,d\n4,4,e", header)
    write_csv("s", "1,0,a\n2,1,b\n3,2,c\n5,4,e\n6,3,d", header)
    assert main(["r.csv", "s.csv", "--step", "1", "--clock", mode, "--status"]) == 0
    assert "inconsistent_pairs" in capsys.readouterr().err
    result = json.loads(Path("report.json").read_text())
    assert result["timeline"]["end"] == "6"
    data = rows()
    assert data[0]["s_status"] == "outside"
    assert [r["s"] for r in data if r["s_status"] == "exact"] == ["0.0", "1.0", "2.0", "4.0", "3.0"]
    conflict = result["sensors"]["s"]["clock"]["conflict"]
    assert [(c["reference_line"], c["local_line"]) for c in conflict] == [(5, 6), (6, 5)]


@pytest.mark.parametrize("phase", [0, 1])
def test_periodic_marker_errors_preserve_exact_matches(write_csv, phase):
    header = "timestamp,value,sync"
    ref = write_csv("r", "\n".join(f"{1000 * i},{i},{i}" for i in range(257)), header)
    local = write_csv(
        "s",
        "\n".join(f"{1000 * i + (i if i % 4 == phase else 0)},{i},{i}" for i in range(257)),
        header,
    )
    result = align_csv({"r": ref, "s": local}, time_unit="ms", step=1, method="exact", status=True)
    sensor = result["sensors"]["s"]
    fit = sensor["clock"]
    assert fit["applied"] and fit["drift_ppm"] == fit["offset_seconds"] == 0
    assert fit["inliers"] == 193 and len(fit["rejected"]) == 64
    assert sensor["input"]["samples"] == fit["pairs"] == 257
    assert sensor["counts"]["exact"] == 193
    assert sensor["end"] == ("256.256" if phase == 0 else "256")
    assert result["timeline"]["rows"] == 257
    assert [p["reference"] for p in fit["rejected"]] == [
        str(i) for i in range(1, 257) if i % 4 == phase
    ]
    assert rows()[255]["s_status"] == "exact"
    if phase == 0:
        screening = fit["screening"]
        assert screening["strategy"] == "blocks"
        assert screening["median_error_ns"] == {"evenly_spaced": 85_000_000, "blocks": 0}


def test_off_grid_periodic_signal_abstains(write_csv):
    def wave(name, offset):
        data = [f"{30 * i + offset},{min(i % 9, 9 - i % 9)}," for i in range(146)]
        return write_csv(name, "\n".join(data), "timestamp,value,sync")

    result = align_csv(
        {"r": wave("r", 0), "s": wave("s", -190)}, time_unit="ms", step=".03", signal_lag=".96"
    )
    sensor = result["sensors"]["s"]
    fit = sensor["clock"]
    assert fit["status"] == "insufficient_evidence" and not fit["applied"]
    assert fit["drift_ppm"] is fit["offset_seconds"] is None
    assert fit["signal"]["outcomes"] == {"ambiguous": 9}
    for detail in fit["signal"]["details"]:
        assert detail["outcome"] == "ambiguous" and detail["evaluations"] <= 105
        first, second = detail["top_peaks"]
        assert first["lag"] != second["lag"]
        assert first["score"] == pytest.approx(1)
        assert second["score"] == pytest.approx(1)
    assert sensor["start"] == "-0.19"


@pytest.mark.parametrize("mode", ["report", "correct"])
def test_two_point_fit_extrapolation_is_visible(write_csv, capsys, mode):
    header = "timestamp,value,sync"
    write_csv("r", "0,3,a\n1,4,b\n3600,6,", header)
    write_csv("s", "0,3,a\n1.001,4,b\n3600,6,", header)
    assert main(["r.csv", "s.csv", "--step", "600", "--clock", mode]) == 0
    assert "extrapolation" in capsys.readouterr().err
    sensor = json.loads(Path("report.json").read_text())["sensors"]["s"]
    fit = sensor["clock"]
    assert fit["residual_dof"] == 0 and fit["drift_ppm"] == 1000
    assert fit["support"] == {
        "reference_start": "0",
        "reference_end": "1",
        "local_start": "0",
        "local_end": "1.001",
        "local_span": "1.001",
        "before": "0",
        "after": "3598.999",
        "long_extrapolation": True,
    }
    assert sensor["end"] == ("3600" if mode == "report" else "3596.403596404")


def test_leading_blanks_multiline_header_and_physical_lines():
    path = Path("data.csv")
    path.write_text(
        '\ufeff\n\n"timestamp",value,"notes\ntext"\n0,3,x\n\n1,nan,y\n', encoding="utf-8"
    )
    report = align_csv({"data": path}, step=1)
    info = report["sensors"]["data"]["input"]
    assert info["rows"] == 2 and info["samples"] == 1
    assert info["invalid"] == [{"line": 7, "reason": "invalid value"}]
    assert rows() == [{"timestamp": "0", "data": "3.0"}]


def test_blank_only_rejected():
    path = Path("empty.csv")
    path.write_text("\n\r\n\n")
    with pytest.raises(ValueError, match="header"):
        align_csv({"empty": path}, step=1)


def test_strict_csv_bare_quote_and_unterminated_field(write_csv):
    ref = write_csv("r", '0,1,a"b', "timestamp,value,sync")
    local = write_csv("s", '1,1,"a""b"', "timestamp,value,sync")
    fit = align_csv({"r": ref, "s": local}, step=1, strict=True)["sensors"]["s"]["clock"]
    assert fit["status"] == "offset_only" and fit["offset_seconds"] == 1
    assert fit["residual_dof"] == 0
    bad = write_csv("bad", '0,1,"unterminated', "timestamp,value,sync")
    with pytest.raises(csv.Error):
        align_csv({"s": bad}, step=1)


def test_clock_off_ignores_repeated_or_reversed_markers(write_csv, capsys):
    header = "timestamp,value,sync"
    write_csv("r", "0,1,a\n1,2,b\n2,3,c", header)
    write_csv("s", "1,3,c\n2,2,b\n3,1,b", header)
    assert main(["r.csv", "s.csv", "--step", "1", "--clock", "off", "--strict"]) == 0
    assert not capsys.readouterr().err
    sensor = json.loads(Path("report.json").read_text())["sensors"]["s"]
    assert sensor["clock"]["status"] == "disabled" and sensor["start"] == "1"
    assert sensor["counts"]["exact"] == 3


def test_negative_exponent_bounds_equal_long_decimal(write_csv):
    write_csv("s", "0,1")
    assert main(["s.csv", "--step", "1e-9", "--start=-2e-9", "--end=-1e-9"]) == 0
    data = rows()
    assert [r["timestamp"] for r in data] == ["-0.000000002", "-0.000000001"]
    assert (
        main(["s.csv", "--step", "1e-9", "--start", "-0.000000002", "--end", "-0.000000001"]) == 0
    )
    assert rows() == data


def test_sparse_auto_gap_and_disabled_checks_are_explicit(write_csv):
    path = write_csv("s", "0,1\n1,2\n601,3")
    sensor = align_csv({"s": path}, step=1, start=301, end=301)["sensors"]["s"]
    assert sensor["interval_count"] == 2 and sensor["auto_gap_insufficient"]
    assert sensor["max_gap"] == "901.5" and rows()[0]["s"] == "2.5"
    assert sensor["outlier_check"] == {"enabled": True, "tested_centers": 0}
    explicit = align_csv({"s": path}, step=1, start=301, end=301, max_gap=2, window=0)
    sensor = explicit["sensors"]["s"]
    assert not sensor["auto_gap_insufficient"]
    assert sensor["max_gap"] == "2" and rows()[0]["s"] == ""
    assert sensor["counts"]["gap"] == 1
    assert sensor["outlier_check"] == {"enabled": False, "tested_centers": 0}


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_auto_gap_evidence_boundary(write_csv, n):
    path = write_csv("s", "\n".join(f"{i},1" for i in range(n)))
    sensor = align_csv({"s": path}, step=1)["sensors"]["s"]
    assert sensor["interval_count"] == n - 1
    assert sensor["auto_gap_insufficient"] == (n < 4)
    assert sensor["max_gap"] == (None if n == 1 else "3")


def test_outlier_centers_count_complete_windows_per_segment(write_csv):
    path = write_csv("s", "\n".join(f"{t},1" for t in [*range(6), *range(10, 15)]))
    sensor = align_csv({"s": path}, step=1, window=5, start=8, end=8)["sensors"]["s"]
    assert sensor["interval_count"] == 10 and not sensor["auto_gap_insufficient"]
    assert sensor["outlier_check"] == {"enabled": True, "tested_centers": 3}
    assert sensor["outliers"] == []


@pytest.mark.parametrize("mode", ["off", "report", "correct"])
def test_example_status_totals_in_all_modes(mode):
    inputs = {key: EXAMPLES / f"{key}.csv" for key in ("probe", "valve", "flow")}
    result = align_csv(inputs, step=1, status=True, clock=mode, method_for={"valve": "previous"})
    assert result["version"] == 2
    data = rows()
    assert len(data) == result["timeline"]["rows"]
    for key, sensor in result["sensors"].items():
        assert sum(sensor["counts"].values()) == len(data)
        for status, count in sensor["counts"].items():
            assert count == sum(r[f"{key}_status"] == status for r in data)
    assert [s["outlier_check"]["tested_centers"] for s in result["sensors"].values()] == [5, 2, 0]


def test_second_replace_failure_detects_equal_size_stale_report(write_csv, monkeypatch, capsys):
    source = write_csv("s", "1,2")
    old = align_csv({"s": source}, step=1)
    output, report = Path("aligned.csv"), Path("report.json")
    old_report = report.read_bytes()
    old_csv = output.read_bytes()
    assert old["csv"] == {"bytes": len(old_csv), "sha256": hashlib.sha256(old_csv).hexdigest()}
    write_csv("s", "1,9")
    replace = Path.replace

    def fail_report(path, destination):
        if destination == report:
            raise PermissionError("simulated failure")
        return replace(path, destination)

    monkeypatch.setattr(Path, "replace", fail_report)
    with pytest.raises(SystemExit) as exc:
        main(["s.csv", "--step", "1"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "CSV changed" in err and "report replacement failed" in err
    assert report.read_bytes() == old_report
    assert rows()[0]["s"] == "9.0"
    assert len(output.read_bytes()) == old["csv"]["bytes"]
    assert hashlib.sha256(output.read_bytes()).hexdigest() != old["csv"]["sha256"]
    assert set(Path(".").iterdir()) == {source, output, report}
