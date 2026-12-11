import pytest
from test_cli import EXAMPLE_CONFIG, GOLDEN_CONFIG, data_dir_with

from cartcheck.cli import load_config
from cartcheck.web import check_keys

KEYS = {"alex": "alex-key-0123456789", "sam": "sam-key-0123456789", "jo": "jo-key-0123456789"}


def with_keys(config: str, keys: dict[str, str]) -> str:
    for name, key in keys.items():
        config = config.replace(f'name = "{name}"', f'name = "{name}"\nkey = "{key}"')
    return config


def test_each_person_s_key_is_read_from_the_config(tmp_path):
    config = load_config(data_dir_with(tmp_path, with_keys(GOLDEN_CONFIG, KEYS)) / "config.toml")
    assert config.keys == KEYS
    check_keys(config)


@pytest.mark.parametrize(
    ("keys", "named"),
    [
        ({"alex": "alex-key-0123456789", "sam": "sam-key-0123456789"}, "jo needs a key"),
        (KEYS | {"sam": "short-key"}, "sam needs a key"),
        (KEYS | {"jo": "change-me-0123456789"}, "jo needs a key"),
        (KEYS | {"jo": KEYS["sam"]}, "sam and jo have the same key"),
    ],
)
def test_serving_refuses_a_missing_short_example_or_shared_key(tmp_path, keys, named):
    config = load_config(data_dir_with(tmp_path, with_keys(GOLDEN_CONFIG, keys)) / "config.toml")
    with pytest.raises(ValueError, match=named):
        check_keys(config)


def test_a_key_that_is_not_text_is_a_config_error(tmp_path):
    config = EXAMPLE_CONFIG.replace('key = "change-me-before-serving"', "key = 1234")
    with pytest.raises(ValueError, match="person 1 needs key as text"):
        load_config(data_dir_with(tmp_path, config) / "config.toml")
