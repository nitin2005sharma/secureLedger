# SecureLedger

SecureLedger is a local B.Tech project for simulated peer-to-peer payments and stock and crypto trading. A reviewer verifies each practice account before it can move funds. The fraud model screens payments and paper trades, and the ledger signs a record of each decision.

## Run on Windows

Use Python 3.12. From this directory, run these commands in PowerShell.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe ml/generate_data.py
.\.venv\Scripts\python.exe ml/train.py
.\.venv\Scripts\python.exe -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

Open [SecureLedger](http://127.0.0.1:8000). The API reference is available at [/docs](http://127.0.0.1:8000/docs).

## Optional fraud datasets

The default training script uses the generated `ml/data/transactions.csv`. These larger datasets are available separately for experiments and require different preprocessing.

- [PaySim](https://www.kaggle.com/datasets/ealaxi/paysim1) contains simulated mobile payments. Use `isFraud` as the label. Its hourly timestamps and lack of device IDs limit which SecureLedger features can be calculated.
- [ULB credit card fraud](https://www.kaggle.com/datasets/mlg-ulb/creditcardfraud) contains anonymized card transactions. Use `Class` as the label for a separate card fraud benchmark.

## Run in Docker

```powershell
docker build -t secureledger .
docker run --rm -p 127.0.0.1:8000:8000 -v secureledger-data:/app/data --name secureledger secureledger
```

Read the generated reviewer key from another terminal with `docker exec secureledger cat /app/data/reviewer-key.txt`.

## Try the project

For a quick presentation, sign in to **Reviewer console** and click **Set up demo**. It creates three verified fictional accounts, a completed ₹1,200 payment, a held ₹38,000 payment, and a dispute tied to the completed payment. The console opens the held case and provides shortcuts to the other two records. Each new setup adds a separate practice scenario.

1. Create a practice account. Copy and save its access key to sign back in, then copy its account ID to receive payments.
2. In **Verification**, submit a fictional profile. The image option accepts JPG and PNG samples for document review.
3. Open **Reviewer console**. Read the key from `data/reviewer-key.txt` on the machine running the server. Select **User identities**, choose the profile, enter a note, and verify the account.
4. Return to your **Account workspace** and add practice funds. Create and verify a second account to try a payment. To try a paper trade, select an NSE stock or cryptocurrency and enter a quantity.
5. In **Activity**, open a dispute for a payment or trade. The **Disputes** panel tracks the review and lets you download a text complaint draft. It uses the counterparty’s verification status and a masked account reference.
6. In **Reviewer console → Flagged activity**, select a payment to see its screening decision, score, model signals, and review controls. Use **Needs action** to find cases waiting for a decision. Open **View audit trail** to show the signed events in order. For other activity, use **Copy reference** from **Activity** and paste it into the lookup under **Ledger integrity**.

The end-to-end demo uses a temporary database and prints the results for KYC, payments, reviews, stock and crypto trades, disputes, and Merkle proofs.

```powershell
.\.venv\Scripts\python.exe demo.py
```

## Optional integrations

| Environment variable | Value |
| --- | --- |
| `SECURELEDGER_DATA_DIR` | Location for the SQLite database and keys. Defaults to `data/`. |
| `SECURELEDGER_ADMIN_KEY` | Reviewer key with at least 24 characters. If omitted, the app generates one on first startup. |
| `SECURELEDGER_LIVE_QUOTES` | Set to `1` to use Yahoo Finance's last available NSE close and CoinGecko INR prices. The default is clearly labeled sample pricing. |
| `COINGECKO_DEMO_API_KEY` | CoinGecko Demo API key for live crypto quotes. |
| `SECURELEDGER_TESSERACT` | Path to a local Tesseract executable. The OCR result indicates whether the submitted name appears in the document. |
| `SECURELEDGER_FACE_DETECTOR` | Path to a YuNet ONNX model used to locate faces. |
| `SECURELEDGER_FACE_RECOGNIZER` | Path to an SFace ONNX model used to compare the document portrait and selfie. |
| `SECURELEDGER_OLLAMA_MODEL` | Local Ollama model name. Defaults to `qwen2.5:0.5b`. Set it to `off` to use template summaries only. |

Use a separate PowerShell session to set these variables before starting the server. When an identity check is unavailable or inconclusive, the application stays in the review queue. Every application requires a reviewer decision. Use fictional profiles and sample images during the demonstration. The application clears the uploaded copies from its database when review is complete.

Market data and optional adapters follow the provider references. [yfinance](https://ranaroussi.github.io/yfinance/reference/yfinance.price_history.html) · [CoinGecko](https://docs.coingecko.com/reference/simple-price) · [OpenCV](https://docs.opencv.org/4.x/d0/dd4/tutorial_dnn_face.html) · [Ollama](https://docs.ollama.com/api/generate)

## RAG investigation

With Ollama running locally, pull the default model once using `ollama pull qwen2.5:0.5b`. In **Reviewer console → Flagged activity**, select a case and click **Generate RAG summary**. SecureLedger matches the recorded fraud signals to fictional reference cases by reason code, then sends the recorded evidence and retrieved cases to Ollama. The console shows the generated text, model name, and verified case citations. The summary appears in the signed audit trail.

The screening decision is recorded before the reviewer requests a summary. The console displays the recorded template when generation is unavailable or there are no matching cases. [Ollama model](https://ollama.com/library/qwen2.5%3A0.5b) · [Ollama structured outputs](https://docs.ollama.com/capabilities/structured-outputs)

## How the code is organized

- `api/main.py` serves the browser app, authenticates users and reviewers, and exposes the API.
- `api/activity.py` applies screening decisions and writes the journal and audit trail in one database transaction. A request ID makes deposit, transfer, and trade retries safe.
- `api/live_features.py` assembles transaction history, device, and relationship features for the model.
- `ledger/` handles the double-entry cash journal, signed audit entries, and Merkle checkpoints.
- `ml/` generates synthetic transfers, trains XGBoost, and turns its TreeSHAP signals into reviewer explanations.
- `static/` contains the browser interface.

## Evaluation and deployment scope

The training script writes the held-out synthetic results to `ml/models/metrics.json`. Treat those results as a reproducible project demonstration. External dataset benchmarks and model validation on stock and crypto activity still need to be run.

The application uses FastAPI, SQLite, and plain JavaScript and runs as a single local server. Authentication uses randomly generated account keys. The project simulates settlement with practice funds and supports optional data and identity signals. Cloud identity, PostgreSQL and Redis, live settlement, and production compliance are outside this local implementation.
