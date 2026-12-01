from __future__ import annotations

import pytest

from usep.ingestion.sensitive.detector import detect
from usep.ingestion.sensitive.patterns import luhn_is_valid

# Synthetic fixtures only — every value below is a widely recognised test/placeholder
# value (industry-standard test card number, a sequential Aadhaar-shaped number
# constructed solely to pass the Verhoeff checksum, the canonical example SSN used
# in countless public specimens, a fabricated PAN) and identifies no real person or
# credential. Never replace these with real values (section 5.6, 9).
TEST_VISA_CARD = "4111 1111 1111 1111"
SYNTHETIC_AADHAAR = "234567890124"  # Verhoeff-valid, sequential digits, not a real number
SYNTHETIC_PAN = "ABCDE1234F"
EXAMPLE_SSN = "123-45-6789"
FAKE_GITLAB_PAT = "glpat-" + "a" * 20  # SYNTHETIC
FAKE_ATLASSIAN_TOKEN = "ATATT3" + "x" * 25  # SYNTHETIC
FAKE_AWS_ACCESS_KEY = "AKIA" + "Q" * 16  # SYNTHETIC
FAKE_PEM_HEADER = "-----BEGIN RSA PRIVATE KEY-----"  # SYNTHETIC
FAKE_BEARER = "Bearer " + "b" * 24


def test_no_match_on_ordinary_text() -> None:
    result = detect("This issue is about the checkout flow timing out under load.")
    assert result.matched is False
    assert result.counts == {}


def test_detects_gitlab_personal_access_token() -> None:
    result = detect(f"token={FAKE_GITLAB_PAT}")
    assert result.matched is True
    assert result.counts == {"Q-SECRET": 1}


def test_detects_atlassian_api_token() -> None:
    result = detect(f"token={FAKE_ATLASSIAN_TOKEN}")
    assert result.counts == {"Q-SECRET": 1}


def test_detects_aws_access_key() -> None:
    result = detect(f"export AWS_ACCESS_KEY_ID={FAKE_AWS_ACCESS_KEY}")
    assert result.counts == {"Q-SECRET": 1}


def test_detects_pem_private_key_header() -> None:
    result = detect(f"{FAKE_PEM_HEADER}\nMIIBogIBAAJ...\n-----END RSA PRIVATE KEY-----")
    assert result.counts == {"Q-SECRET": 1}


def test_detects_bearer_token_in_free_text() -> None:
    result = detect(f"curl -H 'Authorization: {FAKE_BEARER}' https://example.invalid")
    assert result.counts == {"Q-SECRET": 1}


def test_detects_luhn_valid_card_number() -> None:
    result = detect(f"Card on file: {TEST_VISA_CARD}")
    assert result.counts == {"Q-PII": 1}


def test_does_not_match_luhn_invalid_number_of_card_length() -> None:
    result = detect("Order number: 4111 1111 1111 1112")  # last digit flipped, Luhn-invalid
    assert result.matched is False


def test_detects_verhoeff_valid_aadhaar_shaped_number() -> None:
    result = detect(f"Applicant ID {SYNTHETIC_AADHAAR} submitted the form.")
    assert result.counts == {"Q-PII": 1}


def test_does_not_match_aadhaar_shaped_number_with_bad_checksum() -> None:
    broken = SYNTHETIC_AADHAAR[:-1] + str((int(SYNTHETIC_AADHAAR[-1]) + 1) % 10)
    result = detect(f"Applicant ID {broken} submitted the form.")
    assert result.matched is False


def test_detects_pan() -> None:
    result = detect(f"PAN on file: {SYNTHETIC_PAN}")
    assert result.counts == {"Q-PII": 1}


def test_detects_plausible_ssn() -> None:
    result = detect(f"SSN: {EXAMPLE_SSN}")
    assert result.counts == {"Q-PII": 1}


def test_rejects_implausible_ssn_ranges() -> None:
    for value in ("000-12-3456", "666-12-3456", "900-12-3456", "123-00-4567", "123-45-0000"):
        result = detect(f"SSN: {value}")
        assert result.matched is False, value


def test_mixed_secret_and_pii_counts_both_reason_codes() -> None:
    text = f"token={FAKE_GITLAB_PAT} card={TEST_VISA_CARD}"
    result = detect(text)
    assert result.counts == {"Q-SECRET": 1, "Q-PII": 1}


def test_result_never_carries_the_matched_text() -> None:
    result = detect(f"token={FAKE_GITLAB_PAT}")
    for value in result.counts.values():
        assert isinstance(value, int)
    assert FAKE_GITLAB_PAT not in repr(result)


def _first_luhn_valid_epoch_millis() -> int:
    n = 1_700_000_000_000
    while not luhn_is_valid(str(n)):
        n += 1
    return n


def test_epoch_millisecond_timestamp_that_passes_luhn_is_not_a_card_number() -> None:
    timestamp = _first_luhn_valid_epoch_millis()

    assert detect(f'{{"updatedAt": {timestamp}}}').matched is False


def _first_luhn_valid(prefix: str, length: int) -> str:
    n = int(prefix.ljust(length, "0"))
    while not luhn_is_valid(str(n)):
        n += 1
    return str(n)


@pytest.mark.parametrize(
    "card",
    [
        "5555 5555 5555 4444",
        "3782 822463 10005",
        "6011 1111 1111 1117",
        _first_luhn_valid("7", 16),
        _first_luhn_valid("8", 16),
        _first_luhn_valid("9", 16),
        _first_luhn_valid("1", 15),  # UATP cards are the only ones starting with 1
    ],
)
def test_card_numbers_from_other_networks_are_still_detected(card: str) -> None:
    assert detect(f"card {card}").counts == {"Q-PII": 1}


def test_card_number_written_with_non_ascii_digits_is_still_detected() -> None:
    arabic_indic_visa = (
        "\u0664\u0661\u0661\u0661 \u0661\u0661\u0661\u0661 \u0661\u0661\u0661\u0661 \u0661\u0661\u0661\u0661"
    )

    assert detect(f"card {arabic_indic_visa}").counts == {"Q-PII": 1}


@pytest.mark.parametrize("written", ["2345 6789 0124", "2345-6789-0124", "234567890124"])
def test_aadhaar_is_detected_however_it_is_grouped(written: str) -> None:
    assert detect(f"Aadhaar {written}").counts == {"Q-PII": 1}


def test_grouped_aadhaar_with_a_bad_checksum_is_not_a_match() -> None:
    assert detect("ref 2345 6789 0125").matched is False


@pytest.mark.parametrize(
    "text", ["pan 4111111111111111 5 units", "qty 5 4111111111111111", "4111 1111 1111 1111 5"]
)
def test_card_number_next_to_another_digit_group_is_still_detected(text: str) -> None:
    assert detect(text).counts == {"Q-PII": 1}


def test_a_formatted_card_number_is_counted_once_not_also_as_an_aadhaar() -> None:
    assert detect("card 4111 1111 1111 1111").counts == {"Q-PII": 1}


def test_a_long_unbroken_number_is_not_searched_for_cards_inside_it() -> None:
    nanosecond_timestamp = _first_luhn_valid("1", 19)

    assert detect(f'{{"t": {nanosecond_timestamp}}}').matched is False


@pytest.mark.parametrize(
    "text", ["ABCDE1234F", "pan=ABCDE1234F;", '"pan":"ABCDE1234F"', "pan_ABCDE1234F", "abcde1234f"]
)
def test_pan_is_detected_when_uppercase_at_a_word_boundary(text: str) -> None:
    assert detect(text).counts == {"Q-PII": 1}


@pytest.mark.parametrize("text", ["xABCDE1234F", "ABCDE1234F9", "ABCDEF1234F"])
def test_a_pan_shape_inside_a_longer_word_is_not_a_match(text: str) -> None:
    assert detect(text).matched is False


@pytest.mark.parametrize("text", ["ssn 123 45 6789", "ssn 123-45 6789", "ssn 123-45-6789"])
def test_ssn_is_detected_with_hyphens_or_spaces(text: str) -> None:
    assert detect(text).counts == {"Q-PII": 1}


def test_a_plain_nine_digit_number_is_not_treated_as_an_ssn() -> None:
    assert detect("build 123456789 finished").matched is False


@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])
def test_a_bearer_token_is_detected_whatever_the_case_of_the_scheme(scheme: str) -> None:
    assert detect(f"authorization: {scheme} {'b' * 24}").counts == {"Q-SECRET": 1}


def test_an_armored_pgp_private_key_block_is_detected() -> None:
    assert detect("-----BEGIN PGP PRIVATE KEY BLOCK-----\nlQOY").counts == {"Q-SECRET": 1}


def test_bearer_token_with_base64_characters_is_a_secret() -> None:
    from usep.ingestion.sensitive.detector import detect

    assert detect("Authorization: Bearer abcd/efghijklmnopqrstuvwxyz0123").matched  # SYNTHETIC


def test_an_invalid_ssn_area_is_rejected_in_any_digit_script() -> None:
    from usep.ingestion.sensitive.detector import detect

    assert not detect("000-12-3456").matched
    assert not detect(
        "\u0660\u0660\u0660-\u0661\u0662-\u0663\u0664\u0665\u0666"
    ).matched  # Arabic-Indic digits


# SYNTHETIC: each value below is built to match one shape and is not a credential.
@pytest.mark.parametrize(
    "text",
    [
        "ghp_" + "A" * 36,  # GitHub personal access token shape
        "gho_" + "b" * 40,  # GitHub OAuth token shape
        "xoxb-" + "1234567890-abcdefghij",  # Slack bot token shape
        "sk_live_" + "c" * 24,  # Stripe live secret key shape
        'aws_secret_access_key = "' + "W" * 40 + '"',  # AWS secret key next to its name
        "password=hunter2hunter2",  # generic assignment
        "api_key: 'abcd1234efgh'",  # generic assignment, quoted
    ],
)
def test_detects_the_newly_covered_credential_shapes(text: str) -> None:
    result = detect(text)
    assert result.matched is True
    assert result.counts.get("Q-SECRET", 0) >= 1


def test_a_bare_forty_character_string_without_the_aws_name_is_not_flagged_as_a_secret_key() -> None:
    assert detect("W" * 40).counts.get("Q-SECRET", 0) == 0


@pytest.mark.parametrize("text", ['{"score": 0.4111111111111111}', '{"ratio": 0.5555555555555555}'])
def test_a_decimal_float_is_not_read_as_a_card_number(text: str) -> None:
    assert detect(text).counts.get("Q-PII", 0) == 0


@pytest.mark.parametrize(
    "text",
    [
        "password: ********",
        "password: <redacted-value>",
        "api_key=${API_KEY_VALUE}",
        "password: xxxxxxxxxxxx",
    ],
)
def test_a_masked_or_templated_secret_value_is_not_a_secret(text: str) -> None:
    assert detect(text).counts.get("Q-SECRET", 0) == 0


@pytest.mark.parametrize(
    "text", ["DB_PASSWORD=hunter2hunter2", "MY_API_KEY: abcd1234efgh5678", "dbPassword=hunter2hunter2"]
)
def test_a_prefixed_secret_name_is_still_detected(text: str) -> None:
    assert detect(text).counts.get("Q-SECRET", 0) >= 1


@pytest.mark.parametrize(
    "text",
    [
        "client_secret: vault:secret/app/x",
        "api_key: env:APP_API_KEY",
        "password=${DB_PW}",
    ],
)
def test_a_reference_to_a_secret_is_not_a_secret(text: str) -> None:
    assert detect(text).counts.get("Q-SECRET", 0) == 0


@pytest.mark.parametrize(
    "text",
    [
        "api_key=process.env.API_KEY",
        'password = os.environ["DB_PASSWORD"]',
        "secret_key: get_secret_key()",
        'password = getenv("PW")',
    ],
)
def test_a_code_reference_to_a_secret_is_not_a_secret(text: str) -> None:
    assert detect(text).counts.get("Q-SECRET", 0) == 0


@pytest.mark.parametrize(
    "text",
    [
        "password = secret_manager.get()",
        "api_key=config.api_key",
        "api_key: YOUR_API_KEY_HERE",
        "password=change_me_now",
    ],
)
def test_a_dotted_reference_or_placeholder_is_not_a_secret(text: str) -> None:
    assert detect(text).counts.get("Q-SECRET", 0) == 0


def test_a_password_with_a_dot_and_digits_is_still_a_secret() -> None:
    assert detect("password=Hunter.2024!").counts.get("Q-SECRET", 0) >= 1


@pytest.mark.parametrize(
    "text",
    [
        "password=Summer.Winter2024",
        "password=TodoApp2024!",
        "password=$ecretPass99",
        "password=Example123!Real",
        "password=Hunter.2024!",
    ],
)
def test_a_real_password_that_starts_like_a_placeholder_or_reference_is_still_a_secret(text: str) -> None:
    assert detect(text).counts.get("Q-SECRET", 0) >= 1


def test_a_yaml_key_on_the_next_line_is_not_read_as_a_secret_value() -> None:
    assert detect("password:\n    username: alice_smith_dev").counts.get("Q-SECRET", 0) == 0


@pytest.mark.parametrize("text", ["password=hunter2", '"password":"hunter2"'])
def test_a_short_credential_next_to_its_key_name_is_a_secret(text: str) -> None:
    assert detect(text).counts.get("Q-SECRET", 0) >= 1


@pytest.mark.parametrize(
    "payload",
    [
        {"password": "Sup3rS3cret!x"},
        {"db": {"api_key": "abc123xyz789"}},
        {"items": [{"client_secret": "s3cr3tvalue"}]},
    ],
)
def test_a_secret_under_a_json_key_is_scanned_in_context(payload: dict) -> None:
    from usep.ingestion.sensitive.detector import payload_text

    assert detect(payload_text(payload)).counts.get("Q-SECRET", 0) >= 1


@pytest.mark.parametrize("text", ["password: correct.horse.battery", "api_key=abc_def.ghi123"])
def test_a_dotted_passphrase_or_key_is_a_secret(text: str) -> None:
    assert detect(text).counts.get("Q-SECRET", 0) >= 1


@pytest.mark.parametrize(
    "text",
    ["password=Summer(2026)", "api_key=Tk(9x2!abcdef)", "password=your_Sup3rS3cret", "password=<hunter22>"],
)
def test_a_credential_that_looks_like_a_call_or_placeholder_is_still_a_secret(text: str) -> None:
    assert detect(text).counts.get("Q-SECRET", 0) >= 1


@pytest.mark.parametrize(
    "text",
    [
        "token=abcdefgh1234",
        "secret=hunter22hunter",
        "pwd=hunter22",
        "private_key=MIIEabcdefgh1234",
        "access_token=abcd1234efgh",
    ],
)
def test_token_secret_pwd_and_private_key_names_are_secrets(text: str) -> None:
    assert detect(text).counts.get("Q-SECRET", 0) >= 1


@pytest.mark.parametrize("text", ["nextPageToken: abcd1234efgh", "page_token: abcd1234efgh"])
def test_a_pagination_token_is_not_a_secret(text: str) -> None:
    # Payloads are scanned through payload_text, which renames pagination keys before the scan.
    from usep.ingestion.sensitive.detector import payload_text

    key, value = text.split(": ")
    assert detect(payload_text({key: value})).counts.get("Q-SECRET", 0) == 0


def test_a_token_matched_by_its_own_pattern_and_by_its_key_name_counts_once() -> None:
    assert detect(f"token={FAKE_GITLAB_PAT}").counts == {"Q-SECRET": 1}


@pytest.mark.parametrize("text", ['"token": "abc"', "password=abc"])
def test_a_three_character_credential_after_a_key_name_is_a_secret(text: str) -> None:
    assert detect(text).counts.get("Q-SECRET", 0) >= 1


def test_an_aadhaar_number_sent_as_an_integer_is_detected() -> None:
    from usep.ingestion.sensitive.detector import payload_text

    assert detect(payload_text({"applicant": {"aadhaar": int(SYNTHETIC_AADHAAR)}})).matched is True


def test_a_numeric_secret_under_its_key_is_detected() -> None:
    from usep.ingestion.sensitive.detector import payload_text

    assert detect(payload_text({"api_key": 12345678})).counts.get("Q-SECRET", 0) >= 1


def test_a_card_number_used_as_a_key_is_detected_whatever_the_value() -> None:
    from usep.ingestion.sensitive.detector import payload_text

    assert detect(payload_text({"4111111111111111": None})).matched is True
    assert detect(payload_text({"4111111111111111": {"a": "b"}})).matched is True


def test_a_numeric_id_under_an_ordinary_key_is_not_quarantined() -> None:
    from usep.ingestion.sensitive.detector import payload_text

    assert detect(payload_text({"id": 12345678})).matched is False  # short: not scanned under a neutral key


@pytest.mark.parametrize("text", ["private_token", "GITLAB_TOKEN", "gitlabToken", "db_secret"])
def test_a_vendor_prefixed_token_or_secret_key_is_a_secret(text: str) -> None:
    assert detect(f"{text}=k8Hs92Lm0pQw3XzVb7Nd").counts.get("Q-SECRET", 0) >= 1


def test_a_card_prefixed_number_under_a_neutral_key_is_detected() -> None:
    from usep.ingestion.sensitive.detector import payload_text

    assert detect(payload_text({"data": 4111111111111111})).matched is True  # a card, whatever the key
    assert detect(payload_text({"card_number": 4111111111111111})).matched is True


def test_an_aadhaar_number_sent_as_an_integer_under_a_neutral_key_is_detected() -> None:
    from usep.ingestion.sensitive.detector import payload_text

    assert detect(payload_text({"id": 234567890124})).matched is True  # Verhoeff-valid, under an ordinary key


def test_a_card_between_two_digit_groups_is_still_detected() -> None:
    assert detect("ref 12345678901234 4111111111111111 98").counts.get("Q-PII", 0) >= 1


def test_a_card_number_of_another_network_under_a_neutral_key_is_detected() -> None:
    from usep.ingestion.sensitive.detector import payload_text

    assert detect(payload_text({"ref": 3530111333300000})).matched is True  # JCB, Luhn-valid


def test_a_non_card_prefixed_id_under_a_neutral_key_is_not_quarantined() -> None:
    from usep.ingestion.sensitive.detector import payload_text

    assert detect(payload_text({"ref": 9123456789012345678})).matched is False  # a snowflake-style ID


def test_a_short_number_under_a_neutral_key_is_not_quarantined() -> None:
    from usep.ingestion.sensitive.detector import payload_text

    assert detect(payload_text({"shipping_mapping": 4242})).matched is False


def test_an_aadhaar_number_sent_as_an_integer_is_detected_under_a_sensitive_key() -> None:
    from usep.ingestion.sensitive.detector import payload_text

    assert detect(payload_text({"aadhaar": int(SYNTHETIC_AADHAAR)})).matched is True


def test_a_password_that_starts_with_a_reference_prefix_is_still_a_secret() -> None:
    from usep.ingestion.sensitive.detector import payload_text

    assert detect(payload_text({"db_password": "vault:Winter2026!"})).counts.get("Q-SECRET", 0) >= 1


@pytest.mark.parametrize(
    "text",
    ["password: $PROD_DB_PASS2026", "api_key: env:Sk3tchyRealKeyValue", "password: vault:Winter2026!"],
)
def test_a_value_that_only_looks_like_a_reference_is_still_a_secret(text: str) -> None:
    from usep.ingestion.sensitive.detector import payload_text

    key, value = text.split(": ", 1)
    assert detect(payload_text({key: value})).counts.get("Q-SECRET", 0) >= 1


def test_a_plural_card_key_still_scans_its_integer() -> None:
    from usep.ingestion.sensitive.detector import payload_text

    assert detect(payload_text({"cards": [4111111111111111]})).matched is True


def test_a_card_glued_to_a_longer_digit_run_is_still_detected() -> None:
    assert detect("order 41111111111111111234 shipped").counts.get("Q-PII", 0) >= 1


@pytest.mark.parametrize(
    "payload",
    [{"password": {"value": "hunter2-secret-xyz"}}, {"token": [{"value": "k8Hs92Lm0pQw3XzVb7Nd"}]}],
)
def test_a_secret_nested_under_a_sensitive_key_is_scanned_under_that_key(payload: dict) -> None:
    from usep.ingestion.sensitive.detector import payload_text

    assert detect(payload_text(payload)).counts.get("Q-SECRET", 0) >= 1


def test_a_nine_digit_ssn_sent_as_an_integer_under_an_ssn_key_is_detected() -> None:
    from usep.ingestion.sensitive.detector import payload_text

    assert detect(payload_text({"customer": {"ssn": 123456789}})).matched is True
