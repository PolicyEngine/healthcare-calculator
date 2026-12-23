"""The API gives the model numbers and refuses other text."""

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import policyengine_us
import pytest

from api import _shared, calculate, household_size, series, states
from scripts import healthcare_calculator

YEAR = 2026
HOUSEHOLD = {
    "state": "TX",
    "year": YEAR,
    "tax_unit_magi": 30_000,
    "people": [
        {
            "id": "adult_1",
            "role": "head",
            "age": 30,
            "is_pregnant": True,
            "pregnancy_month": 5,
        },
        {"id": "child_1", "role": "dependent", "age": 4},
    ],
}
# The other fields keep the longer routes to a few simulations.
REQUESTS = {
    "calculate": HOUSEHOLD,
    "states": HOUSEHOLD,
    "series": HOUSEHOLD | {"max_magi": 10_000, "step": 10_000},
    "household_size": HOUSEHOLD | {"max_children": 1},
}
ROUTES = {
    "calculate": calculate,
    "states": states,
    "series": series,
    "household_size": household_size,
}
OTHER_TEXT = ["abc", "12 apples", "1,200", "nan", ""]


@pytest.fixture(scope="module")
def ports():
    """A server for each of the API's functions."""
    servers = {
        route: ThreadingHTTPServer(("127.0.0.1", 0), module.handler)
        for route, module in ROUTES.items()
    }
    for server in servers.values():
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield {route: server.server_port for route, server in servers.items()}
    for server in servers.values():
        server.shutdown()
        server.server_close()


@pytest.fixture
def post(ports):
    """Post a request to a route; returns the status and the answer."""

    def send(route, request):
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{ports[route]}/", json.dumps(request).encode()
            ) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    return send


@pytest.fixture(autouse=True)
def no_saved_answers():
    for saved in (
        _shared._household_result_cached,
        _shared._all_states_cached,
        _shared._income_series_cached,
        _shared._household_size_cached,
    ):
        saved.cache_clear()


@pytest.fixture
def given_to_the_model(monkeypatch, no_saved_answers):
    """The households the API builds simulations from."""
    received = []

    class Simulation:
        default_tax_benefit_system_instance = (
            policyengine_us.Simulation.default_tax_benefit_system_instance
        )

        def __init__(self, situation):
            received.append(situation)
            self.people = len(situation["people"])

        def calculate(self, variable, period, map_to=None):
            return [0] * self.people

    monkeypatch.setattr(policyengine_us, "Simulation", Simulation)
    return received


def with_people(**changes):
    """The household with these changes to each person."""
    return {"people": [person | changes for person in HOUSEHOLD["people"]]}


def test_an_ordinary_household_is_unchanged(post, given_to_the_model):
    status, _ = post("calculate", HOUSEHOLD)
    assert status == 200
    assert given_to_the_model == [
        healthcare_calculator.build_household_situation(
            healthcare_calculator.household_input_from_dict(HOUSEHOLD)
        )
    ]


@pytest.mark.parametrize(
    ("route", "simulations"),
    [("calculate", 1), ("states", 51), ("series", 2), ("household_size", 2)],
)
def test_number_text_reaches_the_model_as_a_number(
    post, given_to_the_model, route, simulations
):
    assert post(route, REQUESTS[route])[0] == 200
    numbers = list(given_to_the_model)
    assert len(numbers) == simulations

    given_to_the_model.clear()
    adult, child = HOUSEHOLD["people"]
    text = {
        "tax_unit_magi": "30000",
        "people": [
            adult | {"age": "30", "pregnancy_month": " 5 "},
            child | {"age": "4"},
        ],
    }
    window = {
        field: str(REQUESTS[route][field])
        for field in ("max_magi", "step", "max_children")
        if field in REQUESTS[route]
    }
    assert post(route, REQUESTS[route] | text | window)[0] == 200
    assert given_to_the_model == numbers
    assert not any(
        isinstance(age, str)
        for household in given_to_the_model
        for person in household["people"].values()
        for age in person["age"].values()
    )


def test_number_text_gives_the_same_answer(post):
    status, expected = post("calculate", HOUSEHOLD)
    assert status == 200
    adult, child = HOUSEHOLD["people"]
    text = {
        "year": "2026",
        "tax_unit_magi": "30000",
        "people": [adult | {"age": "30"}, child | {"age": "4"}],
    }
    # The answer repeats the year and the ages as they were sent.
    expected["result"]["year"] = "2026"
    for person, age in zip(expected["result"]["people"], ["30", "4"]):
        person["age"] = age
    assert post("calculate", HOUSEHOLD | text) == (200, expected)


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("text", OTHER_TEXT)
@pytest.mark.parametrize(
    ("field", "message"),
    [
        ("tax_unit_magi", "tax_unit_magi must be a number"),
        ("age", "age for adult_1 must be a number"),
        ("pregnancy_month", "pregnancy_month for adult_1 must be a number"),
        ("year", "year must be a year, such as 2026"),
    ],
)
def test_other_text_is_refused_before_the_model(
    post, given_to_the_model, route, text, field, message
):
    of_a_person = field in ("age", "pregnancy_month")
    changes = with_people(**{field: text}) if of_a_person else {field: text}
    assert post(route, REQUESTS[route] | changes) == (400, {"error": message})
    assert given_to_the_model == []


@pytest.mark.parametrize("text", OTHER_TEXT)
@pytest.mark.parametrize(
    ("route", "field"),
    [("series", "max_magi"), ("series", "step"), ("household_size", "max_children")],
)
def test_other_text_for_a_routes_own_number_is_refused(
    post, given_to_the_model, route, field, text
):
    assert post(route, REQUESTS[route] | {field: text}) == (
        400,
        {"error": f"{field} must be a whole number"},
    )
    assert given_to_the_model == []


@pytest.mark.parametrize("route", ROUTES)
def test_people_that_are_not_a_list_are_refused(post, given_to_the_model, route):
    assert post(route, REQUESTS[route] | {"people": "12"}) == (
        400,
        {"error": "people must be a list"},
    )
    assert given_to_the_model == []


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"state": "abc"}, "Unsupported state code: abc"),
        ({"tax_unit_magi": -3}, "tax_unit_magi must be non-negative"),
        ({"people": []}, "At least one person is required"),
        (with_people(age=-3), "Age must be non-negative for adult_1"),
        (
            with_people(pregnancy_month=10),
            "pregnancy_month must be between 1 and 9 for adult_1",
        ),
    ],
)
def test_the_apps_own_errors_are_unchanged(post, given_to_the_model, changes, message):
    assert post("calculate", HOUSEHOLD | changes) == (400, {"error": message})
    assert given_to_the_model == []
