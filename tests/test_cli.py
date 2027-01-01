from reviewbench.cli import main


def test_schema_command(capsys) -> None:
    assert main(["schema"]) == 0
    assert capsys.readouterr().out.strip() == "1.0.0"


def test_help_exits_cleanly() -> None:
    try:
        main(["--help"])
    except SystemExit as exc:
        assert exc.code == 0


def test_review_help_exits_cleanly() -> None:
    try:
        main(["review", "--help"])
    except SystemExit as exc:
        assert exc.code == 0
