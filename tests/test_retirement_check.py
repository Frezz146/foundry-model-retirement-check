from datetime import date

import pytest

import retirement_check as rc

TODAY = date(2026, 11, 29)


def deployment(**overrides):
    values = {
        "account": "contoso-account",
        "resource_group": "contoso-rg",
        "name": "contoso-chat",
        "model": "gpt-4o-mini",
        "version": "2024-07-18",
        "model_format": "OpenAI",
        "sku": "GlobalStandard",
        "upgrade_option": "OnceNewDefaultVersionAvailable",
    }
    return rc.Deployment(**(values | overrides))


def sku(name, day, usage=None):
    return {
        "name": name,
        "deprecationDate": f"{day}T00:00:00+00:00",
        "usageName": usage or f"OpenAI.{name}.gpt-4o-mini",
    }


def catalog_entry(skus=(), inference="2027-04-14", lifecycle="Deprecating", **overrides):
    values = {
        "format": "OpenAI",
        "name": "gpt-4o-mini",
        "version": "2024-07-18",
        "lifecycleStatus": lifecycle,
        "deprecation": {"inference": f"{inference}T00:00:00Z"} if inference else None,
        "skus": list(skus),
    }
    return values | overrides


def test_sku_date_wins_over_model_date():
    catalog = [catalog_entry([sku("Standard", "2026-03-31"), sku("GlobalStandard", "2027-04-14")])]

    result = rc.find_retirement(deployment(sku="Standard"), catalog)

    assert (result.date, result.source) == (date(2026, 3, 31), "sku")


def test_fine_tune_sku_entries_are_ignored_for_base_models():
    catalog = [
        catalog_entry(
            [
                sku("Standard", "2028-04-13", "OpenAI.Standard.gpt-4o-mini-finetune"),
                sku("Standard", "2027-04-14"),
            ]
        )
    ]

    assert rc.find_retirement(deployment(sku="Standard"), catalog).date == date(2027, 4, 14)


def test_earliest_date_is_used_when_a_sku_is_listed_twice():
    catalog = [
        catalog_entry(
            [
                sku("ProvisionedManaged", "2028-04-13", "OpenAI.ProvisionedManaged"),
                sku("ProvisionedManaged", "2027-04-14", "OpenAI.ProvisionedManaged"),
            ]
        )
    ]

    result = rc.find_retirement(deployment(sku="ProvisionedManaged"), catalog)

    assert result.date == date(2027, 4, 14)


def test_model_date_is_the_fallback_without_a_matching_sku():
    result = rc.find_retirement(deployment(sku="DataZoneStandard"), [catalog_entry()])

    assert (result.date, result.source) == (date(2027, 4, 14), "model")


def test_version_must_match_the_catalog_entry():
    result = rc.find_retirement(deployment(version="2099-01-01"), [catalog_entry()])

    assert (result.date, result.source, result.lifecycle) == (None, "not in catalog", None)


def test_catalog_entry_without_any_date_is_reported_as_unknown():
    result = rc.find_retirement(deployment(), [catalog_entry(inference=None)])

    assert (result.date, result.source) == (None, "no date published")


@pytest.mark.parametrize(
    ("retires", "lifecycle", "expected"),
    [
        (date(2026, 11, 28), "GenerallyAvailable", "RETIRED"),
        (date(2026, 11, 29), "GenerallyAvailable", "RETIRED"),
        (date(2026, 11, 30), "GenerallyAvailable", "SOON"),
        (date(2027, 5, 28), "GenerallyAvailable", "SOON"),
        (date(2027, 5, 29), "GenerallyAvailable", "OK"),
        (date(2027, 5, 29), "Deprecated", "RETIRED"),
        (None, "GenerallyAvailable", "UNKNOWN"),
        (None, "Deprecated", "RETIRED"),
    ],
)
def test_status_by_date_and_lifecycle(retires, lifecycle, expected):
    retirement = rc.Retirement(retires, "sku", lifecycle)

    assert rc.classify(retirement, TODAY, warn_days=180) == expected


@pytest.mark.parametrize(
    ("option", "sku_name", "model_format", "expected"),
    [
        ("NoAutoUpgrade", "GlobalStandard", "OpenAI", "stops working"),
        ("NoAutoUpgrade", "GlobalStandard", "Mistral AI", "stops working"),
        ("OnceNewDefaultVersionAvailable", "Standard", "OpenAI", "upgrades on new default"),
        ("OnceCurrentVersionExpired", "Standard", "OpenAI", "upgrades at retirement"),
        (None, "DataZoneStandard", "OpenAI", "upgrades at retirement"),
        ("OnceNewDefaultVersionAvailable", "ProvisionedManaged", "OpenAI", "manual migration"),
        ("OnceNewDefaultVersionAvailable", "GlobalStandard", "Anthropic", "check provider policy"),
    ],
)
def test_behaviour_at_retirement(option, sku_name, model_format, expected):
    assert rc.describe_upgrade(option, sku_name, model_format) == expected


def row(**overrides):
    return rc.Row(deployment(**overrides), rc.Retirement(date(2027, 4, 14), "sku", "Deprecating"))


def test_report_hides_resource_names_by_default():
    report = rc.build_report([row()], TODAY, warn_days=180, show_names=False, skipped=0)

    assert "contoso" not in report
    assert "account-01" in report
    assert "rg-01" in report
    assert "deployment-01" in report


def test_report_hides_the_custom_suffix_of_fine_tuned_models():
    report = rc.build_report(
        [row(model="gpt-4o-mini-2024-07-18.ft-abc123-contoso")],
        TODAY,
        warn_days=180,
        show_names=False,
        skipped=0,
    )

    assert "contoso" not in report
    assert "gpt-4o-mini-2024-07-18.ft-redacted" in report


def test_report_keeps_names_when_requested():
    report = rc.build_report([row()], TODAY, warn_days=180, show_names=True, skipped=0)

    assert "contoso-account" in report


def test_same_account_gets_the_same_alias():
    report = rc.build_report(
        [row(), row(name="contoso-other")], TODAY, warn_days=180, show_names=False, skipped=0
    )

    assert "account-02" not in report


def test_report_row_shows_days_left_and_both_lifecycle_terms():
    report = rc.build_report([row()], TODAY, warn_days=180, show_names=False, skipped=0)

    assert "| SOON |" in report
    assert "| 2027-04-14 | 136 |" in report
    assert "Deprecating (docs: deprecated)" in report


def test_report_sorts_by_date_with_unknown_last():
    unknown = rc.Row(deployment(name="a"), rc.Retirement(None, "not in catalog", None))
    late = rc.Row(deployment(name="b"), rc.Retirement(date(2028, 1, 1), "sku", None))
    early = row(name="c")

    report = rc.build_report(
        [unknown, late, early], TODAY, warn_days=180, show_names=True, skipped=0
    )

    assert report.index("| c |") < report.index("| b |") < report.index("| a |")


def test_report_mentions_skipped_accounts():
    report = rc.build_report([], TODAY, warn_days=180, show_names=False, skipped=2)

    assert "Skipped accounts: 2" in report


class FakeAz:
    def __init__(self, failing_account=None):
        self.failing_account = failing_account
        self.calls = []

    def __call__(self, args):
        self.calls.append(args)
        if args[:3] == ["cognitiveservices", "account", "list"]:
            return [
                {"name": "good", "resourceGroup": "rg", "kind": "AIServices"},
                {"name": "broken", "resourceGroup": "rg", "kind": "OpenAI"},
                {"name": "other", "resourceGroup": "rg", "kind": "ContentSafety"},
            ]
        account = args[args.index("-n") + 1]
        if account == self.failing_account:
            raise rc.AzError("boom")
        if "list-models" in args:
            return [catalog_entry()]
        return [
            {
                "name": f"{account}-chat",
                "sku": {"name": "GlobalStandard"},
                "properties": {
                    "model": {"format": "OpenAI", "name": "gpt-4o-mini", "version": "2024-07-18"},
                    "versionUpgradeOption": None,
                },
            }
        ]


def test_collect_reads_only_openai_and_ai_services_accounts():
    az = FakeAz()

    rows, skipped = rc.collect(az)

    assert [r.deployment.name for r in rows] == ["good-chat", "broken-chat"]
    assert skipped == 0
    assert not any("other" in call for call in az.calls)


def test_collect_skips_an_account_it_cannot_read_without_logging_its_name(caplog):
    rows, skipped = rc.collect(FakeAz(failing_account="broken"))

    assert [r.deployment.name for r in rows] == ["good-chat"]
    assert skipped == 1
    assert "broken" not in caplog.text


def test_collect_passes_the_subscription_to_every_call():
    az = FakeAz()

    rc.collect(az, subscription="sub-1")

    assert all(call[-2:] == ["--subscription", "sub-1"] for call in az.calls)


def test_main_writes_the_report_to_a_file(tmp_path):
    target = tmp_path / "output" / "report.md"

    code = rc.main(["--output", str(target)], run_az=FakeAz(), today=TODAY)

    assert code == 0
    assert "account-01" in target.read_text(encoding="utf-8")


def test_main_returns_an_error_code_when_accounts_cannot_be_listed(capsys):
    def failing_az(args):
        raise rc.AzError("not logged in")

    code = rc.main([], run_az=failing_az, today=TODAY)

    assert code == 1
    assert capsys.readouterr().out == ""
