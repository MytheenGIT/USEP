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


@pytest.mark.parametrize("text", ["abcde1234f", "id_ABCDE1234F", "pan=ABCDE1234F;", '"pan":"AbCdE1234f"'])
def test_pan_is_detected_in_any_case_and_next_to_punctuation(text: str) -> None:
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
