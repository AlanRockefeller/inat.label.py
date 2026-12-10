"""Telling users when the iNaturalist username they searched for does not exist.

iNaturalist answers a search for a login that does not exist with
422 {"error": "Unknown user_id <login>"}; the app used to report a bare 502
("iNaturalist returned HTTP 422").
"""
import os
from unittest.mock import MagicMock, patch

import requests

os.environ.setdefault("LABELS_DISABLE_FILE_LOGGING", "1")

import app as labels_app
import inat_shared


def _http_error(status, body):
    response = MagicMock(status_code=status)
    if isinstance(body, Exception):
        response.json.side_effect = body
    else:
        response.json.return_value = body
    return requests.exceptions.HTTPError(f"{status} Client Error", response=response)


def _results(results):
    response = MagicMock()
    response.json.return_value = {"results": results}
    return response


def _fake_inat(search_error, suggestions=(), suggestion_error=None, taxa=()):
    """Dispatch inat_api_get by URL the way iNaturalist answers it."""
    calls = []

    def fake(url, **kwargs):
        params = kwargs.get("params") or {}
        calls.append((url, params))
        if url.endswith("/v1/observations") and "user_login" in params:
            raise search_error
        if url.endswith("/v1/users/autocomplete"):
            if suggestion_error is not None:
                raise suggestion_error
            return _results(list(suggestions))
        if url.endswith("/v1/taxa"):
            return _results([{"id": 47170, "name": "Fungi"}])
        if "/v1/taxa/" in url:
            return _results(list(taxa))
        if "/v1/observations/" in url:
            return _results([])
        raise AssertionError(f"unexpected iNaturalist call {url}")

    fake.calls = calls
    return fake


def _find(username="mushroomfan55", taxon="Fungi"):
    labels_app.app.config["TESTING"] = True
    return labels_app.app.test_client().post("/labels/find_observations", data={
        "d1": "2026-06-01", "d2": "2026-06-07", "username": username,
        "taxon": taxon, "source": "inat", "date_mode": "observed",
    })


UNKNOWN_USER = {"error": "Unknown user_id mushroomfan55", "status": 422}


def test_malformed_suggestion_results_still_say_no_such_user():
    for results in (1, "mushroomfan5", {"login": "mushroomfan5"}):
        fake = _fake_inat(_http_error(422, UNKNOWN_USER))
        fake_results = _results(results)

        def fake_with_bad_suggestions(url, **kwargs):
            if url.endswith("/v1/users/autocomplete"):
                fake(url, **kwargs)
                return fake_results
            return fake(url, **kwargs)

        with patch.object(labels_app, "inat_api_get", fake_with_bad_suggestions):
            response = _find()
        assert response.status_code == 404
        error = response.get_json()["error"]
        assert error.startswith("No iNaturalist user has the login 'mushroomfan55'.")
        assert "suggests" not in error


def test_unknown_login_says_no_such_user_instead_of_502():
    fake = _fake_inat(_http_error(422, UNKNOWN_USER))
    with patch.object(labels_app, "inat_api_get", fake), \
            patch.object(labels_app, "log_user_problem") as logged:
        response = _find()
    assert response.status_code == 404
    error = response.get_json()["error"]
    assert error.startswith("No iNaturalist user has the login 'mushroomfan55'.")
    assert "inaturalist.org/people/<login>" in error
    assert "HTTP 422" not in error
    assert "reference" not in response.get_json()
    assert logged.call_args_list[0].args[0] == "inat_user_not_found"
    assert logged.call_args_list[0].kwargs == {"username": "mushroomfan55"}


def test_suggestions_list_logins_with_their_display_names():
    suggestions = [
        {"login": "mushroomfan5", "name": "Mushroomfan Five"},
        {"login": "mushroomfan_jo", "name": ""},
        {"login": "Mushroomfan", "name": "mushroomfan"},
        {"name": "no login"},
        "junk",
    ]
    fake = _fake_inat(_http_error(422, UNKNOWN_USER), suggestions=suggestions)
    with patch.object(labels_app, "inat_api_get", fake):
        error = _find().get_json()["error"]
    assert error.endswith(
        "Logins iNaturalist suggests: mushroomfan5 (Mushroomfan Five), mushroomfan_jo, Mushroomfan."
    )


def test_suggestions_search_what_the_user_typed():
    fake = _fake_inat(_http_error(422, {"error": "Unknown user_id Jane_Doe"}))
    with patch.object(labels_app, "inat_api_get", fake):
        error = _find(username="Jane Doe").get_json()["error"]
    assert "login 'Jane_Doe'" in error
    autocomplete = [p for url, p in fake.calls if url.endswith("/v1/users/autocomplete")]
    assert autocomplete == [{"q": "Jane Doe", "per_page": 5}]


def test_suggestions_are_capped_at_five():
    suggestions = [{"login": f"user{i}"} for i in range(9)]
    fake = _fake_inat(_http_error(422, UNKNOWN_USER), suggestions=suggestions)
    with patch.object(labels_app, "inat_api_get", fake):
        error = _find().get_json()["error"]
    assert "user4." in error and "user5" not in error


def test_failed_or_throttled_suggestion_lookup_still_says_no_such_user():
    for failure in (requests.exceptions.Timeout("slow"), inat_shared.Throttled(5)):
        fake = _fake_inat(_http_error(422, UNKNOWN_USER), suggestion_error=failure)
        with patch.object(labels_app, "inat_api_get", fake):
            response = _find()
        assert response.status_code == 404
        error = response.get_json()["error"]
        assert error.startswith("No iNaturalist user has the login 'mushroomfan55'.")
        assert "suggests" not in error


def test_unknown_user_is_reported_before_a_numeric_taxon_is_second_guessed():
    # iNaturalist names the unknown user even when the taxon is also bad.
    fake = _fake_inat(_http_error(422, UNKNOWN_USER))
    with patch.object(labels_app, "inat_api_get", fake):
        response = _find(taxon="403642387")
    assert response.status_code == 404
    assert response.get_json()["error"].startswith("No iNaturalist user")
    assert not any("/v1/taxa/" in url for url, _ in fake.calls)


def test_unknown_taxon_422_still_gets_the_taxon_explanation():
    fake = _fake_inat(_http_error(422, {"error": "Unknown taxon_id 999999999"}))
    with patch.object(labels_app, "inat_api_get", fake):
        response = _find(taxon="999999999")
    assert response.status_code == 400
    assert response.get_json()["error"].startswith("No iNaturalist taxon has ID 999999999")
    assert not any(url.endswith("/v1/users/autocomplete") for url, _ in fake.calls)


def test_422_without_a_readable_body_keeps_the_upstream_error():
    for body in (ValueError("not json"), {"error": None}, {"status": 422}, ["x"]):
        fake = _fake_inat(_http_error(422, body))
        with patch.object(labels_app, "inat_api_get", fake):
            response = _find()
        assert response.status_code == 502
        assert "iNaturalist returned HTTP 422" in response.get_json()["error"]


def test_other_upstream_failures_are_not_called_unknown_users():
    fake = _fake_inat(_http_error(503, {"error": "Unknown user_id mushroomfan55"}))
    with patch.object(labels_app, "inat_api_get", fake):
        response = _find()
    assert response.status_code == 502
    assert not any(url.endswith("/v1/users/autocomplete") for url, _ in fake.calls)
