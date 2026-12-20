import pytest

from config_layers import (
    CommandLine,
    Defaults,
    DictSource,
    EnvFile,
    Environment,
    JsonFile,
    Kind,
    Schema,
    Setting,
    flatten,
    unflatten,
)

SCHEMA = Schema.of(
    Setting("port", Kind.INTEGER, default=8080),
    Setting("db.host", default="localhost"),
    Setting("db.pool-size", Kind.INTEGER, default=5),
    Setting("debug", Kind.BOOLEAN, default=False),
    Setting("token", default="", secret=True),
)


class TestFlatten:
    def test_nests_into_dots(self):
        assert flatten({"db": {"host": "x"}}) == {"db.host": "x"}

    def test_deeply(self):
        assert flatten({"a": {"b": {"c": 1}}}) == {"a.b.c": 1}

    def test_leaves_flat_keys_alone(self):
        assert flatten({"port": 80}) == {"port": 80}

    def test_an_empty_mapping_is_a_value(self):
        """{} is a setting's value, not a branch with no leaves."""
        assert flatten({"extras": {}}) == {"extras": {}}

    def test_round_trips(self):
        original = {"a": {"b": 1}, "c": 2}
        assert unflatten(flatten(original)) == original

    def test_unflatten_builds_nesting(self):
        assert unflatten({"a.b": 1}) == {"a": {"b": 1}}


class TestDefaults:
    def test_supplies_defaults(self):
        assert Defaults(SCHEMA).load()["port"] == 8080

    def test_omits_required_settings(self):
        schema = Schema.of(Setting("needed"), Setting("optional", default=1))
        assert "needed" not in Defaults(schema).load()


class TestDictSource:
    def test_flattens_nested_values(self):
        assert DictSource({"db": {"host": "x"}}).load() == {"db.host": "x"}

    def test_passes_flat_values_through(self):
        assert DictSource({"port": 9000}).load() == {"port": 9000}


class TestJsonFile:
    def test_reads_a_file(self, tmp_path):
        path = tmp_path / "config.json"
        path.write_text('{"port": 9000, "db": {"host": "db.internal"}}', encoding="utf-8")
        values = JsonFile(path).load()
        assert values == {"port": 9000, "db.host": "db.internal"}

    def test_a_missing_optional_file_is_empty(self):
        assert JsonFile("/nonexistent/config.json").load() == {}

    def test_a_missing_required_file_raises(self):
        with pytest.raises(FileNotFoundError, match="not found"):
            JsonFile("/nonexistent/config.json", required=True).load()

    def test_invalid_json_names_the_file(self, tmp_path):
        """'line 12' alone is useless when five files load."""
        path = tmp_path / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(ValueError, match="bad.json: invalid JSON"):
            JsonFile(path).load()

    def test_a_non_object_top_level_is_refused(self, tmp_path):
        path = tmp_path / "list.json"
        path.write_text("[1, 2, 3]", encoding="utf-8")
        with pytest.raises(ValueError, match="must be an object"):
            JsonFile(path).load()


class TestEnvFile:
    def write(self, tmp_path, content):
        path = tmp_path / ".env"
        path.write_text(content, encoding="utf-8")
        return path

    def test_reads_key_value_lines(self, tmp_path):
        path = self.write(tmp_path, "PORT=9000\nDEBUG=true\n")
        assert EnvFile(path).load() == {"PORT": "9000", "DEBUG": "true"}

    def test_ignores_comments_and_blanks(self, tmp_path):
        path = self.write(tmp_path, "# a note\n\nPORT=1\n")
        assert EnvFile(path).load() == {"PORT": "1"}

    def test_strips_quotes(self, tmp_path):
        path = self.write(tmp_path, 'NAME="quoted value"\nOTHER=\'single\'\n')
        values = EnvFile(path).load()
        assert values["NAME"] == "quoted value" and values["OTHER"] == "single"

    def test_a_hash_inside_quotes_survives(self, tmp_path):
        """Stripping comments before quotes corrupts a password with a '#'."""
        path = self.write(tmp_path, 'TOKEN="abc#123"\n')
        assert EnvFile(path).load()["TOKEN"] == "abc#123"

    def test_a_trailing_comment_is_removed(self, tmp_path):
        path = self.write(tmp_path, "PORT=9000  # the port\n")
        assert EnvFile(path).load()["PORT"] == "9000"

    def test_the_export_prefix_is_tolerated(self, tmp_path):
        path = self.write(tmp_path, "export PORT=9000\n")
        assert EnvFile(path).load() == {"PORT": "9000"}

    def test_an_empty_value_is_kept(self, tmp_path):
        path = self.write(tmp_path, "TOKEN=\n")
        assert EnvFile(path).load() == {"TOKEN": ""}

    def test_an_unparsable_line_names_the_line(self, tmp_path):
        path = self.write(tmp_path, "PORT=1\nthis is not a setting\n")
        with pytest.raises(ValueError, match=r":2: cannot parse"):
            EnvFile(path).load()

    def test_a_missing_optional_file_is_empty(self):
        assert EnvFile("/nonexistent/.env").load() == {}

    def test_a_prefix_filters_and_strips(self, tmp_path):
        path = self.write(tmp_path, "APP_PORT=1\nOTHER=2\n")
        assert EnvFile(path, prefix="APP_").load() == {"PORT": "1"}


class TestEnvironment:
    def test_matches_declared_settings(self):
        environ = {"PORT": "9000", "DB_HOST": "db.internal", "PATH": "/usr/bin"}
        values = Environment(SCHEMA, environ=environ).load()
        assert values == {"port": "9000", "db.host": "db.internal"}

    def test_unrelated_variables_are_ignored(self):
        """A stray PATH or HOME must not be read as configuration."""
        assert "PATH" not in Environment(SCHEMA, environ={"PATH": "/usr/bin"}).load()

    def test_hyphens_in_a_name_become_underscores(self):
        values = Environment(SCHEMA, environ={"DB_POOL_SIZE": "20"}).load()
        assert values == {"db.pool-size": "20"}

    def test_a_prefix_is_honoured(self):
        environ = {"APP_PORT": "9000", "PORT": "1"}
        assert Environment(SCHEMA, prefix="APP_", environ=environ).load() == {"port": "9000"}

    def test_without_a_schema_every_prefixed_variable_is_read(self):
        environ = {"APP_PORT": "1", "OTHER": "2"}
        assert Environment(prefix="APP_", environ=environ).load() == {"port": "1"}

    def test_unknown_prefixed_variables_are_reported(self):
        """A near-miss like APP_PRT is a typo worth surfacing."""
        environ = {"APP_PORT": "1", "APP_PRT": "2"}
        source = Environment(SCHEMA, prefix="APP_", environ=environ)
        assert source.unknown_variables() == ["APP_PRT"]

    def test_no_unknowns_without_a_prefix(self):
        assert Environment(SCHEMA, environ={"X": "1"}).unknown_variables() == []


class TestCommandLine:
    def test_space_separated(self):
        assert CommandLine(["--port", "9000"]).load() == {"port": "9000"}

    def test_equals_separated(self):
        assert CommandLine(["--port=9000"]).load() == {"port": "9000"}

    def test_a_bare_flag_is_true(self):
        assert CommandLine(["--debug"]).load() == {"debug": "true"}

    def test_a_no_prefix_is_false(self):
        assert CommandLine(["--no-debug"]).load() == {"debug": "false"}

    def test_hyphens_map_to_the_declared_name(self):
        values = CommandLine(["--db-host", "x"], schema=SCHEMA).load()
        assert values == {"db.host": "x"}

    def test_a_dotted_name_works_directly(self):
        assert CommandLine(["--db.host=x"], schema=SCHEMA).load() == {"db.host": "x"}

    def test_positional_arguments_are_ignored(self):
        assert CommandLine(["serve", "--port", "1", "extra"]).load() == {"port": "1"}

    def test_a_flag_followed_by_a_flag_is_true(self):
        assert CommandLine(["--debug", "--port", "1"]).load() == {
            "debug": "true", "port": "1"
        }

    def test_a_trailing_flag_is_true(self):
        assert CommandLine(["--port", "1", "--debug"]).load()["debug"] == "true"

    def test_empty_argv(self):
        assert CommandLine([]).load() == {}


class TestPriority:
    def test_layers_are_ordered_lowest_to_highest(self):
        priorities = [
            Defaults(SCHEMA).priority,
            DictSource({}).priority,
            JsonFile("x").priority,
            EnvFile("x").priority,
            Environment(SCHEMA).priority,
            CommandLine([]).priority,
        ]
        assert priorities == sorted(priorities)
        assert len(set(priorities)) == len(priorities)
