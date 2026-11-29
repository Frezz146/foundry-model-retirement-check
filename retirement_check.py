"""List model deployments in Microsoft Foundry with their retirement dates (read only)."""

import argparse
import json
import logging
import shutil
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

logger = logging.getLogger("retirement_check")

ACCOUNT_KINDS = {"AIServices", "OpenAI"}

# The API names differ from the documentation: "Deprecated" in the API means retired.
LIFECYCLE_LABELS = {
    "Deprecating": "Deprecating (docs: deprecated)",
    "Deprecated": "Deprecated (docs: retired)",
}

COLUMNS = (
    "Status",
    "Account",
    "Resource group",
    "Deployment",
    "Model",
    "Version",
    "SKU",
    "Lifecycle",
    "Retires",
    "Days left",
    "Date source",
    "At retirement",
)


class AzError(Exception):
    pass


@dataclass(frozen=True)
class Deployment:
    account: str
    resource_group: str
    name: str
    model: str
    version: str
    model_format: str
    sku: str
    upgrade_option: str | None


@dataclass(frozen=True)
class Retirement:
    date: date | None
    source: str
    lifecycle: str | None


@dataclass(frozen=True)
class Row:
    deployment: Deployment
    retirement: Retirement


class Anonymizer:
    def __init__(self):
        self._aliases: dict[tuple[str, str], str] = {}
        self._counts: Counter[str] = Counter()

    def alias(self, kind: str, value: str) -> str:
        key = (kind, value.lower())
        if key not in self._aliases:
            self._counts[kind] += 1
            self._aliases[key] = f"{kind}-{self._counts[kind]:02d}"
        return self._aliases[key]


def _to_date(value: str) -> date:
    return datetime.fromisoformat(value).astimezone(UTC).date()


def find_retirement(deployment: Deployment, catalog: list[dict]) -> Retirement:
    wanted = (deployment.model_format, deployment.model, deployment.version)
    entry = next(
        (m for m in catalog if (m.get("format"), m.get("name"), m.get("version")) == wanted),
        None,
    )
    if entry is None:
        return Retirement(None, "not in catalog", None)

    lifecycle = entry.get("lifecycleStatus")
    sku_dates = [
        _to_date(sku["deprecationDate"])
        for sku in entry.get("skus") or []
        if sku.get("name") == deployment.sku
        and sku.get("deprecationDate")
        # Fine-tuned variants share the SKU name but retire later.
        and not (sku.get("usageName") or "").endswith("-finetune")
    ]
    if sku_dates:
        return Retirement(min(sku_dates), "sku", lifecycle)

    inference = (entry.get("deprecation") or {}).get("inference")
    if inference:
        return Retirement(_to_date(inference), "model", lifecycle)
    return Retirement(None, "no date published", lifecycle)


def classify(retirement: Retirement, today: date, warn_days: int) -> str:
    if retirement.date is not None and retirement.date <= today:
        return "RETIRED"
    if retirement.lifecycle == "Deprecated":
        return "RETIRED"
    if retirement.date is None:
        return "UNKNOWN"
    return "SOON" if (retirement.date - today).days <= warn_days else "OK"


def describe_upgrade(option: str | None, sku: str, model_format: str) -> str:
    if "Provisioned" in sku:
        return "manual migration"
    if option == "NoAutoUpgrade":
        return "stops working"
    if model_format != "OpenAI":
        return "check provider policy"
    if option == "OnceNewDefaultVersionAvailable":
        return "upgrades on new default"
    if option in (None, "OnceCurrentVersionExpired"):
        return "upgrades at retirement"
    return "unknown option"


def _public_model_name(model: str) -> str:
    # The suffix of a fine-tuned model is chosen by its owner and may name a customer.
    base, marker, _ = model.partition(".ft-")
    return f"{base}.ft-redacted" if marker else model


def build_report(
    rows: list[Row], today: date, warn_days: int, show_names: bool, skipped: int
) -> str:
    anonymizer = Anonymizer()
    ordered = sorted(rows, key=lambda r: (r.retirement.date is None, r.retirement.date or date.max))
    statuses: Counter[str] = Counter()
    table = [f"| {' | '.join(COLUMNS)} |", f"|{'---|' * len(COLUMNS)}"]

    for row in ordered:
        item, retirement = row.deployment, row.retirement
        status = classify(retirement, today, warn_days)
        statuses[status] += 1
        account, group, name, model = item.account, item.resource_group, item.name, item.model
        if not show_names:
            account = anonymizer.alias("account", item.account)
            group = anonymizer.alias("rg", item.resource_group)
            name = anonymizer.alias("deployment", f"{item.account}/{item.name}")
            model = _public_model_name(item.model)
        cells = (
            status,
            account,
            group,
            name,
            model,
            item.version,
            item.sku,
            LIFECYCLE_LABELS.get(retirement.lifecycle, retirement.lifecycle or "n/a"),
            retirement.date.isoformat() if retirement.date else "n/a",
            str((retirement.date - today).days) if retirement.date else "n/a",
            retirement.source,
            describe_upgrade(item.upgrade_option, item.sku, item.model_format),
        )
        table.append(f"| {' | '.join(cells)} |")

    summary = ", ".join(f"{key}: {statuses[key]}" for key in ("RETIRED", "SOON", "OK", "UNKNOWN"))
    return "\n".join(
        [
            f"Checked on {today.isoformat()}, SOON means {warn_days} days or less",
            "",
            f"Deployments: {len(rows)}, {summary}",
            f"Skipped accounts: {skipped}",
            "",
            *table,
            "",
        ]
    )


def run_az_cli(args: list[str]):
    executable = shutil.which("az")
    if executable is None:
        raise AzError("Azure CLI not found")
    result = subprocess.run(
        [executable, *args, "-o", "json"], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        # stderr is dropped on purpose because it contains resource names.
        raise AzError(f"az exited with code {result.returncode}")
    return json.loads(result.stdout)


def collect(run_az, subscription: str | None = None) -> tuple[list[Row], int]:
    scope = ["--subscription", subscription] if subscription else []
    accounts = [
        a
        for a in run_az(["cognitiveservices", "account", "list", *scope])
        if a["kind"] in ACCOUNT_KINDS
    ]
    rows: list[Row] = []
    skipped = 0

    for index, account in enumerate(accounts, start=1):
        logger.info("Checking account %d of %d", index, len(accounts))
        target = ["-n", account["name"], "-g", account["resourceGroup"], *scope]
        try:
            deployments = run_az(["cognitiveservices", "account", "deployment", "list", *target])
            catalog = (
                run_az(["cognitiveservices", "account", "list-models", *target])
                if deployments
                else []
            )
        except AzError as error:
            logger.warning("Skipping account %d of %d: %s", index, len(accounts), error)
            skipped += 1
            continue

        for raw in deployments:
            model = raw["properties"]["model"]
            item = Deployment(
                account=account["name"],
                resource_group=account["resourceGroup"],
                name=raw["name"],
                model=model["name"],
                version=model.get("version") or "",
                model_format=model.get("format") or "",
                sku=raw["sku"]["name"],
                upgrade_option=raw["properties"].get("versionUpgradeOption"),
            )
            rows.append(Row(item, find_retirement(item, catalog)))

    return rows, skipped


def main(argv: list[str] | None = None, run_az=run_az_cli, today: date | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subscription", help="subscription id or name, default: az default")
    parser.add_argument("--warn-days", type=int, default=180, help="threshold for SOON")
    parser.add_argument("--show-names", action="store_true", help="do not anonymize names")
    parser.add_argument("--output", type=Path, help="write the report to this file")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    try:
        rows, skipped = collect(run_az, args.subscription)
    except AzError as error:
        logger.error("Could not list accounts, are you signed in with az login? %s", error)
        return 1

    report = build_report(
        rows,
        today or datetime.now(UTC).date(),
        args.warn_days,
        args.show_names,
        skipped,
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report, encoding="utf-8")
    else:
        sys.stdout.write(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
