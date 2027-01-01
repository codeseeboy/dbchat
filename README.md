# dbchat

A chatbot service that answers questions from your databases. It returns the answer, the result
table and the query it used. The LLM and the databases are set in config.

It works with PostgreSQL, MySQL, SQL Server and MongoDB, can combine several databases in one
answer, and has a chat widget for other websites. Read [Before real users](#before-real-users)
before you open it to others.

## Start it

You need Docker, and [uv](https://docs.astral.sh/uv/) to run it without Docker or to run the tests.

1. Copy `.env.example` to `.env`.
2. Put your own LLM key in `GROQ_API_KEY` there. You can make one at
   [console.groq.com/keys](https://console.groq.com/keys). To use Gemini, Claude or a model on your
   own computer instead, see [Change the LLM](#change-the-llm).
3. Start the demo database and the chatbot, both in Docker:

```powershell
docker compose --profile app up -d --build --wait
```

4. Open http://127.0.0.1:8000/?project=helpdesk and log in as `helpdesk-lead` with
   `demo-helpdesk-password`. Try: *How many tickets came from the customers of each country?*

If the chat says that the language model is unavailable, `docker compose logs dbchat` shows why, for
example a missing or wrong key. After a change in `.env`, run the command of step 3 again.

To run the chatbot without Docker, for example while you change it, start only the database:

```powershell
docker compose up -d --wait
uv run python -m dbchat
```

The API is described at http://127.0.0.1:8000/docs. Choose **Authorize** and enter
`demo-analyst-key` to try it.

## Two projects, one service

Each file in `config/` is a project with its own users, databases and LLM. The two examples:

| Project | Databases | Users |
|---|---|---|
| `demo` | shop | API keys, and `demo-india` with a password |
| `helpdesk` | helpdesk and shop | `helpdesk-lead` with a password, `helpdesk-agent` with an API key |

## Put the chat on another website

Add this line to the page, with the address of your service:

```html
<script src="https://chat.example.com/widget.js" data-project="helpdesk" data-title="Ask our data"></script>
```

It adds a button in the corner. Add the website to the project file, or browsers will block it:

```yaml
allowed_origins: [https://www.example.com]
```

People log in inside the widget. The login ends when they close the tab, or after `session_hours`.
The widget's source is in `widget/`. After a change, run `npm install` and `npm run build` there.

The widget also draws a chart when it fits the result: a line for dates, a pie for up to 5 parts of
a whole, and bars for other categories. The table always stays below it. The rules are in
`widget/src/pickChart.ts`, and `npm test` checks them.

## Add your own project or database

Copy `config/demo.yaml` to a new file. Each file is one project. A database needs only
an entry under `databases`, a connection string in `.env`, and its tables listed under `roles`.

Give the service its own login that can only read. It refuses to use a login that can write:

```sql
CREATE ROLE chatbot_reader LOGIN PASSWORD '…' NOSUPERUSER;
ALTER ROLE chatbot_reader SET default_transaction_read_only = on;
GRANT USAGE ON SCHEMA public TO chatbot_reader;
GRANT SELECT ON customers, orders TO chatbot_reader;  -- only what the chatbot needs
```

| `type` | Connection string | `schemas` |
|---|---|---|
| `postgres` | `postgresql://user:password@host:5432/database` | default `[public]` |
| `mysql` | `mysql://user:password@host:3306/database`, optional `?ssl_ca=/path/ca.pem` | the database name |
| `sqlserver` | `sqlserver://user:password@host:1433/database`, optional `?encryption=require` | default `[dbo]` |
| `mongodb` | `mongodb://user:password@host:27017/database` | the database name |

The read-only login for the other types:

```sql
-- MySQL
CREATE USER chatbot_reader IDENTIFIED BY '…';
GRANT SELECT ON shop.customers TO chatbot_reader;

-- SQL Server, in the database itself
CREATE LOGIN chatbot_reader WITH PASSWORD = '…';
CREATE USER chatbot_reader FOR LOGIN chatbot_reader;
GRANT SELECT ON dbo.Customers TO chatbot_reader;
```

```js
// MongoDB
db.createUser({user: "chatbot_reader", pwd: "…", roles: [{role: "read", db: "shop"}]})
```

`demo/config/all.yaml` has a working example of all three. To try them (they need about 2 GB of
memory in Docker):

```powershell
docker compose --profile all up -d --wait
$env:DBCHAT_CONFIG_DIR = "demo/config"; uv run python -m dbchat
```

MongoDB is different in some ways:

- Fields are found by reading 500 random documents per collection. A field that none of them has
  cannot be used.
- A nested field is named by its path, such as `address.city`, also in `hidden_columns`.
- It has no column comments. Explain fields and their values in `table_descriptions`, for example
  `orders: status is pending, shipped, delivered or cancelled`.
- A row filter is a JSON condition on the collection's own fields. If orders do not hold the
  country, they cannot be filtered by it, so do not give that role the collection.

SQL Server has no read-only transactions. There the read-only login is the only protection in the
database itself, behind the validator.

Restart after a config change. After a change to the tables, call
`POST /v1/admin/databases/{name}/sync`.

Settings that matter for security:

| Setting | Effect |
|---|---|
| `roles.*.databases` | Tables that a role may see. Other tables do not exist for it. `["*"]` means all. |
| `hidden_columns` | Never shown, and not usable in filters or sorting. A name that does not exist is an error. |
| `masked_columns` | Shown as `***` (`full`) or `***1234` (`last4`). Filters and sorting also see only the mask. |
| `roles.*.unmasked` | Masked columns that a role sees in full. |
| `roles.*.row_filters` | A condition per table: SQL, or JSON for MongoDB. The role sees only matching rows, whatever the LLM asks for. |
| `users.*.attributes` | Values for the filters, used as `:name`. A missing one stops the start. |
| `send_rows_to_llm` | `false` (the default): the user gets the rows, the LLM only column names and the row count. |
| `row_limit`, `timeout_seconds` | Limits for each query. |

A row filter covers one table. Tables and views that repeat its data need their own filter: see
`country_manager` in `config/demo.yaml`, where orders and order items follow the customer.

With `send_rows_to_llm: true`, rows go to the LLM provider. Questions, table names and column
names always do.

## Questions across databases

If a role may use more than one database, the LLM runs one query on each. The service keeps these
results for the current question and names them `r1`, `r2` and so on. The LLM then joins them with
one more SQL query, which passes the same validator. So the service does the matching, not the LLM.

- The results are already filtered and masked for the user. A masked column cannot be used to join.
- If one of the databases has `send_rows_to_llm: false`, the LLM does not see the joined rows.
- Up to `agent.combine_row_limit` rows (5000) are kept per result. A join on an incomplete result
  is refused, as its numbers would be wrong.
- Set `agent.max_steps` to about 14, as such questions need more steps.

## Users and login

Programs send an API key (`api_key_env`) as `Authorization: Bearer <key>`. People log in with
`POST /v1/login` (`project`, `username`, `password`) and send the token they get in the same way,
until `session_hours` pass, they call `POST /v1/logout`, or their password changes. Five wrong
passwords from one address lock that user out there for 15 minutes.

Make a password hash, put it in `.env`, and name it as the user's `password_hash_env`:

```powershell
uv run python -m dbchat --hash-password
```

The demo user `demo-india` (password `demo-india-password`) sees only customers in India and their
orders, with masked email addresses.

## Before real users

- Replace all demo keys and passwords.
- Put HTTPS in front of the service. It speaks plain HTTP and listens only on this computer.
- Behind a proxy, let uvicorn see the real client addresses, as the login lock counts per address.
- Run the accuracy test with questions about your own data.
- In Docker, all people behind the same proxy or gateway share one address for the login lock.

## Change the LLM

The demo projects use `openai/gpt-oss-120b` at Groq. Groq's free plan allows only 8,000 tokens a
minute, so questions can take long or fail there. To use something else, replace `llm` in each
project file in `config/`, and put the key in `.env` under the name in `api_key_env`.

Gemini, or any other provider with an OpenAI-style API and tool calling:

```yaml
llm:
  provider: openai_compatible
  base_url: https://generativelanguage.googleapis.com/v1beta/openai
  model: gemini-3.8-flash
  api_key_env: GEMINI_API_KEY
```

Claude. This model needs 30-day data retention. Leave out `temperature`, which current models
reject. If a safety check declines a question, the API may let another Claude model answer it.

```yaml
llm:
  provider: anthropic
  model: claude-opus-5-6
  api_key_env: ANTHROPIC_API_KEY
  extra_body: {output_config: {effort: medium}}
```

A model on your own computer with [Ollama](https://ollama.com), without a key:

```yaml
llm:
  provider: ollama
  base_url: http://host.docker.internal:11434   # without Docker: http://127.0.0.1:11434
  model: gemma4:12b
  timeout_seconds: 180
  context_tokens: 16384                         # Ollama cuts off longer conversations without an error
  extra_body: {think: false}
```

Ollama keeps earlier conversations in normal RAM, by default up to 8 GB. If the computer has little,
set `LLAMA_ARG_CACHE_RAM=0` and `LLAMA_ARG_CTX_CHECKPOINTS=2` for the Ollama service.

So far only Ollama has been used with real questions: `gemma4:12b` got all 38 of the accuracy
questions right. The other adapters are tested against recorded response shapes, not yet with a real
key.

## How a query is checked

1. The validator parses the SQL and accepts only syntax and functions on a list.
2. It resolves each table and column against what the user may see, and rejects the rest.
3. Row filters and masks are built into the SQL, below everything the LLM wrote.
4. It runs SQL generated from the checked result, not the text that the LLM wrote.
5. The database adds a read-only login, a read-only transaction (PostgreSQL and MySQL), a timeout
   and a row limit.

For MongoDB, the query is a JSON pipeline. Only stages and operators on a list are accepted, and
every collection is first reduced to the allowed rows and fields, before the LLM's stages run.

If a harmless function is rejected, add it to the lists in `dbchat/security/sql_validator.py`
or `mongo_validator.py`.

## Tests

```powershell
uv run pytest
uv run python -m dbchat.evaluate tests/accuracy/demo.yaml --project demo --user demo-analyst
uv run python -m dbchat.evaluate tests/accuracy/helpdesk.yaml --project helpdesk --user helpdesk-lead
```

The first command needs no LLM. Tests for databases that are not running are skipped. The other two
ask the real LLM 20 and 6 questions and compare the rows with those of a query that is known to be
right. Make such a file for each of your databases.

## Where things are

| Folder | Contents |
|---|---|
| `dbchat/api/` | HTTP endpoints, API keys and login |
| `dbchat/agent/` | Agent loop, prompt and the 4 tools |
| `widget/` | React source of the chat widget |
| `dbchat/llm/` | LLM interface and adapters |
| `dbchat/connectors/` | Database interface and one file per database type |
| `dbchat/security/` | Query validators, permissions, row filters and masking |
| `dbchat/catalog/` | Table descriptions and table search |
| `dbchat/store/` | Chat history, audit log and feedback, in `data/dbchat.sqlite3` |

The audit log holds every question and query, also rejected ones. Result rows are not stored, but
answers are, and they can contain values from your data.
