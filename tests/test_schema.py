import pytest

from config_layers import (
    MISSING,
    Kind,
    Schema,
    Setting,
    parse_bool,
    parse_duration,
    parse_float,
    parse_int,
    parse_list,
    parse_size,
)


class TestParseBool:
    @pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "y", "on", "sim", True])
    def test_truthy_spellings(self, value):
        assert parse_bool(value) is True

    @pytest.mark.parametrize("value", ["0", "false", "FALSE", "no", "n", "off", "nao", False])
    def test_falsy_spellings(self, value):
        assert parse_bool(value) is False

    def test_the_string_false_is_not_true(self):
        """Python truthiness makes 'false' true, which turns features on."""
        assert parse_bool("false") is False

    @pytest.mark.parametrize("value", ["maybe", "2", "", "sure"])
    def test_ambiguous_values_are_refused(self, value):
        with pytest.raises(ValueError, match="not a boolean"):
            parse_bool(value)


class TestParseDuration:
    @pytest.mark.parametrize(
        "value,expected",
        [("30", 30.0), ("30s", 30.0), ("5m", 300.0), ("1h", 3600.0),
         ("2d", 172800.0), ("500ms", 0.5), ("1.5h", 5400.0), (45, 45.0)],
    )
    def test_parses_units(self, value, expected):
        assert parse_duration(value) == pytest.approx(expected)

    def test_is_case_insensitive(self):
        assert parse_duration("5M") == 300.0

    @pytest.mark.parametrize("value", ["soon", "5 weeks", ""])
    def test_rejects_nonsense(self, value):
        with pytest.raises(ValueError, match="not a duration"):
            parse_duration(value)


class TestParseSize:
    @pytest.mark.parametrize(
        "value,expected",
        [("1024", 1024), ("1KB", 1000), ("1KiB", 1024), ("10MB", 10_000_000),
         ("1MiB", 1_048_576), ("1GB", 1_000_000_000), ("1GiB", 1_073_741_824)],
    )
    def test_parses_units(self, value, expected):
        assert parse_size(value) == expected

    def test_decimal_and_binary_differ(self):
        """Conflating KB and KiB is how disk budgets drift."""
        assert parse_size("1KB") != parse_size("1KiB")

    def test_rejects_nonsense(self):
        with pytest.raises(ValueError, match="not a size"):
            parse_size("big")


class TestParseNumbers:
    def test_integer_from_string(self):
        assert parse_int("42") == 42

    def test_underscores_are_allowed(self):
        assert parse_int("1_000") == 1000

    def test_a_whole_float_is_accepted(self):
        assert parse_int("5.0") == 5

    def test_a_fractional_value_is_refused(self):
        """Silently truncating a timeout of 2.5 to 2 is worse than failing."""
        with pytest.raises(ValueError, match="whole number"):
            parse_int("2.5")

    def test_a_boolean_is_not_an_integer(self):
        with pytest.raises(ValueError, match="boolean"):
            parse_int(True)

    def test_float_from_string(self):
        assert parse_float("2.5") == pytest.approx(2.5)

    def test_float_rejects_a_boolean(self):
        with pytest.raises(ValueError, match="boolean"):
            parse_float(False)


class TestParseList:
    def test_from_a_comma_string(self):
        assert parse_list("a, b ,c") == ["a", "b", "c"]

    def test_from_a_sequence(self):
        assert parse_list(["a", "b"]) == ["a", "b"]

    def test_empty_string_is_an_empty_list(self):
        assert parse_list("") == []

    def test_blank_pieces_are_dropped(self):
        assert parse_list("a,,b,") == ["a", "b"]


class TestSetting:
    def test_requires_a_name(self):
        with pytest.raises(ValueError, match="must have a name"):
            Setting("")

    def test_no_default_means_required(self):
        assert Setting("x").required

    def test_a_none_default_is_not_required(self):
        """None is a value; MISSING is the absence of one."""
        assert not Setting("x", default=None).required

    def test_env_name_is_derived(self):
        assert Setting("db.pool-size").env_name == "DB_POOL_SIZE"

    def test_an_invalid_default_fails_at_declaration(self):
        """Better than failing on the first deployment that reads it."""
        with pytest.raises(ValueError, match="invalid default"):
            Setting("port", Kind.INTEGER, default="not a number")

    def test_inverted_bounds_rejected(self):
        with pytest.raises(ValueError, match="minimum exceeds maximum"):
            Setting("x", Kind.INTEGER, default=1, minimum=10, maximum=5)

    def test_coerces_to_its_type(self):
        assert Setting("port", Kind.INTEGER, default=80).coerce("8080") == 8080

    def test_validates_choices(self):
        setting = Setting("mode", default="a", choices=("a", "b"))
        assert setting.validate("a") == []
        assert setting.validate("c")

    def test_validates_bounds(self):
        setting = Setting("workers", Kind.INTEGER, default=4, minimum=1, maximum=64)
        assert setting.validate(4) == []
        assert setting.validate(0) and setting.validate(100)

    def test_a_custom_validator_runs(self):
        setting = Setting(
            "url",
            default="https://x",
            validator=lambda v: "must be https" if not v.startswith("https") else None,
        )
        assert setting.validate("http://x")
        assert setting.validate("https://x") == []

    def test_reports_every_problem_at_once(self):
        setting = Setting("x", Kind.INTEGER, default=5, minimum=10, choices=(1, 2))
        assert len(setting.validate(0)) == 2

    def test_describe_hides_a_secret_default(self):
        description = Setting("token", default="hunter2", secret=True).describe()
        assert "hunter2" not in description and "<secret>" in description

    def test_describe_mentions_required(self):
        assert "required" in Setting("x").describe()


class TestSchema:
    def test_builds_from_settings(self):
        schema = Schema.of(Setting("a", default=1), Setting("b", default=2))
        assert len(schema) == 2 and "a" in schema

    def test_duplicate_names_rejected(self):
        with pytest.raises(ValueError, match="duplicate setting"):
            Schema.of(Setting("a", default=1), Setting("a", default=2))

    def test_unknown_lookup_raises(self):
        with pytest.raises(KeyError, match="unknown setting"):
            Schema.of().get("nope")

    def test_lists_required_names(self):
        schema = Schema.of(Setting("needed"), Setting("optional", default=1))
        assert schema.required_names == ["needed"]

    def test_lists_secret_names(self):
        schema = Schema.of(Setting("token", default="x", secret=True), Setting("a", default=1))
        assert schema.secret_names == frozenset({"token"})

    def test_env_name_index(self):
        schema = Schema.of(Setting("db.host", default="x"))
        assert "DB_HOST" in schema.by_env_name()

    def test_is_iterable(self):
        schema = Schema.of(Setting("a", default=1))
        assert [s.name for s in schema] == ["a"]

    def test_describe_lists_everything(self):
        schema = Schema.of(Setting("a", default=1, help="the a"))
        assert "the a" in schema.describe()
