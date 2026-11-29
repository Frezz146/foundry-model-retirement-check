# foundry-model-retirement-check

List every model deployment in Microsoft Foundry with its lifecycle status and retirement date.

The script only reads. It calls three Azure CLI commands and never changes a resource:

- `az cognitiveservices account list`
- `az cognitiveservices account deployment list`
- `az cognitiveservices account list-models`

## Requirements

- Python 3.11 or later
- [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli), signed in with `az login`
- Read access to the subscription. The `Reader` role should be enough, but this has not been tested with `Reader` alone

The script uses the standard library only.

## Usage

Check which subscription is active:

```bash
az account show --query name
```

Run the check and write the report to the ignored `output/` folder:

```bash
python3 retirement_check.py --output output/report.md
```

| Option | Meaning | Default |
|---|---|---|
| `--subscription` | Subscription ID or name | Azure CLI default |
| `--warn-days` | Mark deployments as `SOON` within this many days | `180` |
| `--show-names` | Keep real account, resource group and deployment names | off |
| `--output` | Write the report to a file instead of standard output | standard output |

## Reading the report

See [examples/sample_report.md](examples/sample_report.md), which contains synthetic data.

| Status | Meaning |
|---|---|
| `RETIRED` | The retirement date has passed or the catalog marks the model as retired |
| `SOON` | The model retires within `--warn-days` |
| `OK` | The model retires later |
| `UNKNOWN` | The model version is missing from the catalog or has no date, so check it by hand |

### The lifecycle names differ from the documentation

| API value `lifecycleStatus` | Term in the documentation |
|---|---|
| `Deprecating` | deprecated: still works, new deployments for existing customers only |
| `Deprecated` | retired: no longer works |

### How the date is chosen

The date of the matching SKU wins over the date of the model, because the same model version can retire on different days per SKU. Entries for fine tuned variants are ignored. If a SKU is listed more than once, the earliest date counts.

### The column "At retirement"

It follows the `versionUpgradeOption` of the deployment as described in [Model retirements](https://learn.microsoft.com/azure/foundry/openai/concepts/model-retirements). An automatic upgrade needs a replacement model, so do not rely on it without checking the [retirement schedule](https://learn.microsoft.com/azure/foundry/openai/concepts/model-retirement-schedule). For `UNKNOWN` rows the column only repeats the setting.

## Privacy

Names are anonymized by default, including the custom suffix of fine tuned models. The report still shows which models you use and how many deployments exist. Decide whether you want to publish that.

## Limits

- Dates come from the model catalog of each account. The script does not call any model
- Only accounts of kind `AIServices` and `OpenAI` are checked
- One subscription per run

## Development

```bash
uv run pytest
```

```bash
uv run ruff check .
```
