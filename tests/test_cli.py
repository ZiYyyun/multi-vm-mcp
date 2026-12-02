import json

from typer.testing import CliRunner

from vm_mcp.cli import app


def test_init_add_list_remove(tmp_path):
    config_path = tmp_path / "config.toml"
    runner = CliRunner()

    result = runner.invoke(app, ["init", "--config", str(config_path)])
    assert result.exit_code == 0, result.output
    assert config_path.exists()

    result = runner.invoke(
        app,
        [
            "vm",
            "add",
            "--name",
            "win",
            "--provider",
            "vmware",
            "--path",
            str(tmp_path / "win.vmx"),
            "--config",
            str(config_path),
        ],
    )
    assert result.exit_code == 0, result.output

    result = runner.invoke(app, ["vm", "list", "--config", str(config_path)])
    assert "win" in result.output

    result = runner.invoke(
        app, ["vm", "remove", "--name", "win", "--config", str(config_path)]
    )
    assert result.exit_code == 0, result.output
    assert "win" not in config_path.read_text(encoding="utf-8")


def test_install_print_json(tmp_path):
    config_path = tmp_path / "config.toml"
    result = CliRunner().invoke(
        app,
        ["install", "cursor", "--print", "--config", str(config_path)],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["mcpServers"]["vm-mcp"]["args"][0] == "-m"


def test_version():
    result = CliRunner().invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.output.strip() == "0.1.0"
