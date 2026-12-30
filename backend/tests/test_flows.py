import ast
from pathlib import Path

import pytest

import argus
from argus import flows
from argus.flows import CaptureNotReady, load_flows, read_flows, read_ground_truth

HEADER = (
    "StartTime,Dur,Proto,SrcAddr,Sport,Dir,DstAddr,Dport,State,"
    "sTos,dTos,TotPkts,TotBytes,SrcBytes,Label"
)
PACKAGE = Path(argus.__file__).parent


def line(proto="tcp", src="147.32.84.1", sport="1050", dst="8.8.8.8", dport="80", label="x"):
    return (
        f"2011/08/18 15:39:35.087798,2.5,{proto},{src},{sport},  ->,{dst},{dport},"
        f"S_RA,0,0,4,300,100,flow={label}"
    )


def write(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "x.binetflow"
    path.write_text("\n".join([HEADER, *lines]) + "\n")
    return path


def test_columns_and_values(tmp_path):
    frame = read_flows(write(tmp_path, line()))
    assert tuple(frame.columns) == flows.FLOW_COLUMNS
    row = frame.row(0, named=True)
    assert row["row"] == 2  # the header is line 1
    assert (row["bytes_out"], row["bytes_in"], row["service"]) == (100, 200, "tcp/80")
    assert row["start"].isoformat() == "2011-08-18T15:39:35.087798"


@pytest.mark.parametrize(
    ("kwargs", "service"),
    [
        ({"proto": "rtp", "dport": "5004"}, "udp/5004"),
        ({"proto": "udt", "dport": "7000"}, "udp/7000"),
        ({"proto": "icmp", "sport": "0x0008", "dport": "0x1234"}, "icmp"),
        ({"proto": "icmp", "sport": "", "dport": ""}, "icmp"),
        ({"sport": "80", "dport": "443"}, "tcp/443"),
    ],
)
def test_kept_rows(tmp_path, kwargs, service):
    assert read_flows(write(tmp_path, line(**kwargs)))["service"].to_list() == [service]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"src": "8.8.4.4"},
        {"proto": "arp"},
        {"dst": "224.0.0.251"},
        {"dst": "255.255.255.255"},
        {"dst": "147.32.84.255"},
        {"sport": "80", "dport": "2000"},  # the source is the server side
        {"dport": ""},
    ],
)
def test_dropped_rows(tmp_path, kwargs):
    assert read_flows(write(tmp_path, line(**kwargs), line())).height == 1


def test_labels_do_not_change_flows(tmp_path):
    a = read_flows(write(tmp_path, line(label="From-Botnet-V45-TCP")))
    b = read_flows(write(tmp_path, line(label="Background")))
    assert a.equals(b)


def test_ground_truth_uses_campus_sources_and_bot_wins(tmp_path):
    path = write(
        tmp_path,
        line(src="147.32.84.1", label="From-Normal-V45-Jist"),
        line(src="147.32.84.1", label="From-Botnet-V45-TCP"),
        line(src="147.32.84.2", label="From-Normal-V45-Jist"),
        line(src="147.32.84.3", label="Background"),
        line(src="147.32.84.4", label="To-Botnet-V45-UDP"),
        line(src="9.9.9.9", label="From-Botnet-V45-TCP"),
    )
    assert read_ground_truth(path) == {"147.32.84.1": "bot", "147.32.84.2": "normal"}


def test_incomplete_or_missing_capture_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(flows, "RAW_DIR", tmp_path)
    with pytest.raises(CaptureNotReady):
        load_flows("52")
    (tmp_path / "52.binetflow").write_text(HEADER)
    with pytest.raises(CaptureNotReady):
        load_flows("52")


def test_only_evaluation_reads_labels():
    """No module but eval_detection may name the label reader or the label column."""
    banned = {"load_ground_truth", "read_ground_truth", "Label"}
    for path in PACKAGE.glob("*.py"):
        if path.name in {"flows.py", "eval_detection.py"}:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            names = {getattr(node, key, None) for key in ("id", "attr", "name", "value")}
            assert not banned & {n for n in names if isinstance(n, str)}, path.name
