from showcase_spec import (
    ASSET_ROOT, GIF_MAX_BYTES, GIF_SCENES, LANGUAGES, PROJECT_SPECS,
    SHOT_MAX_BYTES, SHOTS, TOTAL_MAX_BYTES, scene_keys, shot_keys,
)


def test_each_language_has_four_gifs_and_six_shots():
    for lang in LANGUAGES:
        assert scene_keys(lang) == {"hero", "template", "try-log", "databank"}
        assert shot_keys(lang) == {
            "projects", "api-stub", "template", "databank", "logs", "ai",
        }


def test_captions_and_durations_are_present():
    for lang in LANGUAGES:
        for scene in GIF_SCENES[lang]:
            assert 10 <= scene["duration_s"] <= 15
            assert scene[f"caption_{lang}"].strip()


def test_project_codes_are_language_specific():
    assert PROJECT_SPECS["zh"]["code"] == "showcase-zh-orders"
    assert PROJECT_SPECS["en"]["code"] == "showcase-en-orders"
    assert PROJECT_SPECS["zh"]["code"] != PROJECT_SPECS["en"]["code"]


def test_en_names_have_no_cjk():
    spec = PROJECT_SPECS["en"]
    texts = [spec["name"], spec["description"]]
    for section in ("dirs", "apis", "examples", "bank"):
        texts += list(spec[section].values())
    for text in texts:
        assert not any("一" <= ch <= "鿿" for ch in text)


def test_asset_limits_are_the_agreed_values():
    assert GIF_MAX_BYTES == 4 * 1024 * 1024
    assert SHOT_MAX_BYTES == 500 * 1024
    assert TOTAL_MAX_BYTES == 25 * 1024 * 1024
    assert str(ASSET_ROOT) == "docs/showcase/assets"
