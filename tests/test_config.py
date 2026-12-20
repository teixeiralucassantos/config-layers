import pytest

from config_layers import (
    REDACTED,
    CommandLine,
    ConfigLoader,
    Defaults,
    DictSource,
    Environment,
    JsonFile,
    Kind,
    Schema,
    Setting,
    ValidationError,
    load,
)

SCHEMA = Schema.of(
    Setting("port", Kind.INTEGER, default=8080, minimum=1, maximum=65535,
            help="the port to bind"),
    Setting("db.host", default="localhost"),
    Setting("db.timeout", Kind.DURATION, default="30s"),
    Setting("debug", Kind.BOOLEAN, default=False),
    Setting("log.level", default="info", choices=("debug", "info", "warn", "error")),
    Setting("max.upload", Kind.SIZE, default="10MB"),
    Setting("allowed.hosts", Kind.LIST, default=[]),
    Setting("api.token", default="", secret=True),
)


class TestResolution:
    def test_defaults_apply_when_nothing_else_does(self):
        assert load(SCHEMA)["port"] == 8080

    def test_a_higher_layer_wins(self):
        config = load(SCHEMA, DictSource({"port": 9000}), CommandLine(["--port", "7000"]))
        assert config["port"] == 7000

    def test_order_of_registration_does_not_matter(self):
        """Priority is data, not a list position."""
        high = CommandLine(["--port", "7000"])
        low = DictSource({"port": 9000})
        assert load(SCHEMA, high, low)["port"] == 7000

    def test_values_are_coerced_to_their_type(self):
        config = load(SCHEMA, DictSource({"port": "9000", "debug": "yes"}))
        assert config["port"] == 9000 and config["debug"] is True

    def test_durations_become_seconds(self):
        assert load(SCHEMA, DictSource({"db.timeout": "5m"}))["db.timeout"] == 300.0

    def test_sizes_become_bytes(self):
        assert load(SCHEMA, DictSource({"max.upload": "1GiB"}))["max.upload"] == 1_073_741_824

    def test_lists_split(self):
        config = load(SCHEMA, DictSource({"allowed.hosts": "a.test, b.test"}))
        assert config["allowed.hosts"] == ["a.test", "b.test"]

    def test_an_explicit_none_is_preserved(self):
        schema = Schema.of(Setting("thing", default="x"))
        assert load(schema, DictSource({"thing": None}))["thing"] is None


class TestAccess:
    @pytest.fixture
    def config(self):
        return load(SCHEMA, DictSource({"port": 9000}))

    def test_item_access(self, config):
        assert config["port"] == 9000

    def test_attribute_access(self, config):
        assert config.port == 9000

    def test_dotted_names_via_attribute(self, config):
        assert config.db_host == "localhost"

    def test_get_with_a_fallback(self, config):
        assert config.get("nope", "fallback") == "fallback"

    def test_contains(self, config):
        assert "port" in config and "nope" not in config

    def test_unknown_item_raises(self, config):
        with pytest.raises(KeyError, match="unknown setting"):
            config["nope"]

    def test_unknown_attribute_raises(self, config):
        with pytest.raises(AttributeError, match="no setting named"):
            config.nope

    def test_methods_are_not_shadowed_by_settings(self, config):
        assert callable(config.get) and callable(config.dump)

    def test_length_and_iteration(self, config):
        assert len(config) == len(SCHEMA)
        assert "port" in list(config)


class TestProvenance:
    def test_reports_the_winning_layer(self):
        config = load(SCHEMA, DictSource({"port": 9000}))
        assert config.source_of("port") == "dict"
        assert config.source_of("db.host") == "defaults"

    def test_remembers_what_was_overridden(self):
        config = load(SCHEMA, DictSource({"port": 9000}), CommandLine(["--port", "7000"]))
        resolution = config.resolution("port")
        assert resolution.was_overridden
        assert [name for name, _ in resolution.overridden] == ["defaults", "dict"]

    def test_lists_overridden_settings(self):
        config = load(SCHEMA, DictSource({"port": 9000}))
        assert [r.name for r in config.overridden()] == ["port"]

    def test_lists_settings_from_one_source(self):
        config = load(SCHEMA, DictSource({"port": 9000, "debug": True}))
        assert config.from_source("dict") == ["debug", "port"]

    def test_explain_shows_the_chain(self):
        config = load(SCHEMA, DictSource({"port": 9000}), CommandLine(["--port", "7000"]))
        text = config.explain("port")
        assert "from cli" in text and "overrode 9000 from dict" in text

    def test_explain_hides_a_secret(self):
        config = load(SCHEMA, DictSource({"api.token": "hunter2"}))
        text = config.explain("api.token")
        assert "hunter2" not in text and REDACTED in text


class TestSecrets:
    def test_dump_redacts(self):
        config = load(SCHEMA, DictSource({"api.token": "hunter2"}))
        assert "hunter2" not in config.dump()

    def test_dump_shows_other_values(self):
        assert "9000" in load(SCHEMA, DictSource({"port": 9000})).dump()

    def test_as_dict_redacts_by_default(self):
        config = load(SCHEMA, DictSource({"api.token": "hunter2"}))
        assert config.as_dict()["api.token"] == REDACTED

    def test_as_dict_can_reveal_deliberately(self):
        config = load(SCHEMA, DictSource({"api.token": "hunter2"}))
        assert config.as_dict(redact=False)["api.token"] == "hunter2"

    def test_the_value_itself_is_still_readable(self):
        """Redaction is for display; the application needs the real value."""
        config = load(SCHEMA, DictSource({"api.token": "hunter2"}))
        assert config["api.token"] == "hunter2"

    def test_diff_never_leaks_a_secret(self):
        a = load(SCHEMA, DictSource({"api.token": "one"}))
        b = load(SCHEMA, DictSource({"api.token": "two"}))
        assert a.diff(b)["api.token"] == (REDACTED, REDACTED)


class TestValidation:
    def test_a_missing_required_setting_is_reported(self):
        schema = Schema.of(Setting("database.url", help="connection string"))
        with pytest.raises(ValidationError, match="required"):
            load(schema)

    def test_a_required_setting_can_be_supplied(self):
        schema = Schema.of(Setting("database.url"))
        assert load(schema, DictSource({"database.url": "x"}))["database.url"] == "x"

    def test_a_value_out_of_range_is_reported(self):
        with pytest.raises(ValidationError, match="above the maximum"):
            load(SCHEMA, DictSource({"port": 99999}))

    def test_a_value_outside_the_choices_is_reported(self):
        with pytest.raises(ValidationError, match="not one of"):
            load(SCHEMA, DictSource({"log.level": "verbose"}))

    def test_an_uncoercible_value_names_its_source(self):
        with pytest.raises(ValidationError, match="from dict"):
            load(SCHEMA, DictSource({"port": "not a number"}))

    def test_every_problem_is_reported_at_once(self):
        """Three bad settings should be learned in one run, not three."""
        with pytest.raises(ValidationError) as info:
            load(SCHEMA, DictSource({"port": 99999, "log.level": "verbose", "debug": "maybe"}))
        assert len(info.value.problems) == 3

    def test_the_message_lists_the_problems(self):
        with pytest.raises(ValidationError, match="configuration problem"):
            load(SCHEMA, DictSource({"port": 0}))


class TestUnknownKeys:
    def test_an_unknown_key_is_refused_by_default(self):
        with pytest.raises(ValidationError, match="unknown setting"):
            load(SCHEMA, DictSource({"prot": 9000}))

    def test_a_near_miss_gets_a_suggestion(self):
        """A key the schema does not know is almost always a typo."""
        with pytest.raises(ValidationError) as info:
            load(SCHEMA, DictSource({"prot": 9000}))
        assert "did you mean 'port'" in info.value.problems[0]

    def test_an_unrelated_key_gets_no_suggestion(self):
        with pytest.raises(ValidationError) as info:
            load(SCHEMA, DictSource({"zzzzzzz": 1}))
        assert "did you mean" not in info.value.problems[0]

    def test_strict_can_be_switched_off(self):
        config = load(SCHEMA, DictSource({"prot": 9000}), strict=False)
        assert config["port"] == 8080

    def test_the_offending_source_is_named(self):
        with pytest.raises(ValidationError) as info:
            load(SCHEMA, CommandLine(["--prot", "1"]))
        assert "from cli" in info.value.problems[0]


class TestLoader:
    def test_sources_can_be_added_fluently(self):
        loader = ConfigLoader(SCHEMA).add(Defaults(SCHEMA)).add(DictSource({"port": 9000}))
        assert loader.load()["port"] == 9000

    def test_the_or_operator_adds_a_source(self):
        loader = ConfigLoader(SCHEMA, [Defaults(SCHEMA)]) | DictSource({"port": 9000})
        assert loader.load()["port"] == 9000

    def test_a_full_stack_resolves_in_order(self, tmp_path):
        path = tmp_path / "config.json"
        path.write_text('{"port": 9000, "db": {"host": "from-file"}}', encoding="utf-8")

        config = ConfigLoader(
            SCHEMA,
            [
                Defaults(SCHEMA),
                JsonFile(path),
                Environment(SCHEMA, environ={"DB_HOST": "from-env"}),
                CommandLine(["--port", "7000"]),
            ],
        ).load()

        assert config["port"] == 7000              # cli beat the file
        assert config["db.host"] == "from-env"     # env beat the file
        assert config["debug"] is False            # nothing set it
        assert config.source_of("port") == "cli"


class TestDiff:
    def test_reports_changed_values(self):
        a = load(SCHEMA, DictSource({"port": 8080}))
        b = load(SCHEMA, DictSource({"port": 9000}))
        assert a.diff(b)["port"] == (8080, 9000)

    def test_identical_configs_differ_in_nothing(self):
        assert load(SCHEMA).diff(load(SCHEMA)) == {}

    def test_unchanged_settings_are_omitted(self):
        a = load(SCHEMA, DictSource({"port": 8080}))
        b = load(SCHEMA, DictSource({"port": 9000}))
        assert "db.host" not in a.diff(b)


class TestExport:
    def test_flat_by_default(self):
        assert "db.host" in load(SCHEMA).as_dict()

    def test_nested_on_request(self):
        nested = load(SCHEMA).as_dict(nested=True)
        assert nested["db"]["host"] == "localhost"

    def test_dump_can_hide_sources(self):
        assert "[defaults]" not in load(SCHEMA).dump(show_sources=False)

    def test_dump_shows_sources_by_default(self):
        assert "[defaults]" in load(SCHEMA).dump()


class TestEnvFileIntegration:
    """An env file must reach the loader, not be silently dropped."""

    def write(self, tmp_path, content):
        path = tmp_path / ".env"
        path.write_text(content, encoding="utf-8")
        return path

    def test_env_names_map_to_setting_names(self, tmp_path):
        from config_layers import EnvFile

        path = self.write(tmp_path, 'APP_API_TOKEN="s3cr3t"\nAPP_MAX_UPLOAD=50MB\n')
        config = ConfigLoader(
            SCHEMA, [Defaults(SCHEMA), EnvFile(path, prefix="APP_", schema=SCHEMA)]
        ).load()

        assert config["api.token"] == "s3cr3t"
        assert config["max.upload"] == 50_000_000
        assert config.source_of("api.token") == "envfile"

    def test_a_hash_in_a_quoted_secret_survives_the_whole_stack(self, tmp_path):
        from config_layers import EnvFile

        path = self.write(tmp_path, 'APP_API_TOKEN="s3cr3t#withhash"\n')
        config = ConfigLoader(
            SCHEMA, [Defaults(SCHEMA), EnvFile(path, prefix="APP_", schema=SCHEMA)]
        ).load()
        assert config["api.token"] == "s3cr3t#withhash"

    def test_dotted_setting_names_are_reachable(self, tmp_path):
        from config_layers import EnvFile

        path = self.write(tmp_path, "APP_DB_HOST=db.from-file\n")
        config = ConfigLoader(
            SCHEMA, [Defaults(SCHEMA), EnvFile(path, prefix="APP_", schema=SCHEMA)]
        ).load()
        assert config["db.host"] == "db.from-file"

    def test_a_typo_is_reported_rather_than_ignored(self, tmp_path):
        from config_layers import EnvFile

        path = self.write(tmp_path, "APP_PRT=1\n")
        source = EnvFile(path, prefix="APP_", schema=SCHEMA)
        assert source.unknown_variables() == ["PRT"]

    def test_the_environment_still_overrides_the_file(self, tmp_path):
        from config_layers import EnvFile

        path = self.write(tmp_path, "APP_DB_HOST=from-file\n")
        config = ConfigLoader(
            SCHEMA,
            [
                Defaults(SCHEMA),
                EnvFile(path, prefix="APP_", schema=SCHEMA),
                Environment(SCHEMA, prefix="APP_", environ={"APP_DB_HOST": "from-env"}),
            ],
        ).load()
        assert config["db.host"] == "from-env"
