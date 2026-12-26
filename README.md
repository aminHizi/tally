<img src="tally/web/logo.svg" alt="" width="72">

# Tally

Know how your business is doing, from the files you already have, with numbers you can check.

Drop in the Excel or CSV exports from your till, web shop or invoicing. Tally shows your sales, best sellers,
quiet customers and unpaid invoices, and answers questions in plain English. It runs on your own computer
and needs no AI. It also connects to a Postgres database.

![Demo: two shop exports become an overview, questions are answered or refused, and a double count is avoided](docs/demo.gif)

*The shop and its customers are made up, and loading waits are shortened. [Full-quality video](docs/demo.mp4), 68 seconds.*

Most "chat with your data" tools ask a language model to write SQL. When the SQL is subtly
wrong, the number still looks fine, and the person reading it can't tell. Tally is built so that
this is hard to do:

1. **It says what it did to your files.** Title rows, totals at the bottom, currency signs, comma decimals and
   old Windows encodings are put right, and each repair is listed. If 03/04 could be March or April, it asks.
2. **Everyday questions become fixed reports, not generated SQL.** Each checks that every sale line was counted
   once and that the parts add up to the total. If a check fails, you get no number.
3. **A word it doesn't know is never dropped.** "Sales excluding vouchers" doesn't quietly become "sales".
4. **It works out the data model itself.** With several files or a database without documentation, it finds how
   the tables connect, shows its evidence, and asks only about real choices.
5. **You can see the translation.** Every answer says how it was understood and shows its SQL.

![The overview of the example shop: sales this month, the last 12 months, best sellers and customers](docs/overview.png)

## Run it

**Without installing anything (Windows).** `python packaging/build.py` makes a `dist/Tally` folder. Zip it and send
it: the other person unzips it and double-clicks `Tally.exe`. The program isn't signed, so Windows warns the first
time. The folder has a short guide that explains this.

**From the source**, with Python 3.13:

```
pip install -e .
tally
```

Your browser opens by itself. Try the example shop, or add your own files.

- **Next month**, add the new export. A file with the same name replaces the old one, and one with the same
  columns is added to it. Your choices and saved questions stay.
- **"Is this right?"** under Your data shows which column Tally takes as sales, customer or product. Change any of them.
- **Where things are kept:** a copy of your files in `.tally` in your user folder, readable by anyone who can sign in to
  your account. Deleting the data in Tally removes it. A database connection string is never saved.

### Using an AI for freer wording

Off by default for your own data, even if a key is set. Turn it on in Settings, where you can read the exact text it
receives: your question, and the table and column names. Values from your files, such as category names, are sent only for columns
you tick. The key goes in your system's password store.

**Gemini** has a free plan. Create a key at https://aistudio.google.com/apikey. On the free plan Google may use what
you send and people may read it, so don't use it with confidential data. In the EEA, Switzerland and the UK, Google
requires its paid service if you offer the app to other people. `TALLY_GEMINI_MODEL` sets the models, separated by commas.

**Claude** is paid.

```
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

With `ant auth login`, also set `TALLY_PLANNER=claude`. The default model needs 30-day data retention;
set `TALLY_CLAUDE_MODEL` to change it.

## What you can ask

With a list of sales or invoices, no AI needed:

| | |
|---|---|
| How are we doing | "sales last month", "sales this month vs last month", "average sale by month" |
| What and who | "best selling products last month", "top 5 customers this year", "sales by staff", "margin by product" |
| When | "busiest day of the week", "sales by hour" |
| One thing | "how many mugs did Ben Carter buy", "how much was paid by card in november" |
| Who to call | "who hasn't ordered in 60 days", "unpaid invoices", "how much does Ben Carter owe me", "which invoices are 30 days late" |
| Money in and out | "what did we spend on software", "profit this year after expenses", "how long do clients take to pay" |
| Side by side | "cash or card", "product sales compared to services", "this saturday vs last saturday" |
| Less obvious | "refund rate", "income after fees", "how many orders used a discount code", "which products sell together" |

With any data:

| | |
|---|---|
| Totals | "total balance by city", "top 5 customers by transaction amount" |
| The records themselves | "give me an example of the transactions", "the transaction with the highest fee", "which accounts are frozen?" |
| Percentages | "what percent of loans are late for each purpose", "share of transactions by channel" |
| Ratios | "disputes per transaction for each channel" |
| Growth | "growth of fees by quarter" |
| Limits on a group | "customers with more than 3 accounts" |
| With and without | "customers who don't have a loan", "accounts with no transactions in December 2025" |
| Anything else in the data, with an AI | "median fee by channel", "running total of fees in 2025", "average days from a transaction to its dispute" |
| Follow-ups, with an AI | "only in 2025", "by month instead" |

- **Typing mistakes** are put right on your computer with [RapidFuzz](https://github.com/rapidfuzz/RapidFuzz),
  and Tally says so. A misspelled person is never guessed: it asks which one you meant.
- **When it can't answer**, it says which part and offers questions that work.
- **When the AI is busy or gives up**, the offline reader gets a try. It answers only if it understands every word.

### How WrenAI is used

Optional, and only together with an AI: `pip install -e ".[wren]"`. It brings about 500 MB of libraries.

WrenAI is an open-source semantic layer for SQL written by AI. Tally translates its own model into Wren's
modelling language, so nobody has to write one. When a question doesn't fit Tally's format:

1. The AI writes SQL over the model. It sees names and categories, never rows.
2. Wren accepts only a read of this model's tables, and fills in each table's definition, so "ATM", "atm"
   and " ATM " are one channel without the AI knowing.
3. Tally follows every join and rejects SQL that would add up a repeated record. Wren doesn't check this.
4. It runs in a read-only transaction with a 30-second limit. If a step fails, the AI is told why and
   gets two more tries. After that there is no answer.

Tally's own format still comes first, because only there can an answer be calculated twice.

## Star and snowflake schemas

The Links page designs one for each kind of event in your data, such as payments or orders.

![A star schema for transactions: account, customer, branch and date around it](docs/schema.png)

- It works out what is an event and what describes one, then draws it. **Star** folds small lookups into
  their parent; **snowflake** keeps every list apart, as stored.
- It asks only what the data can't show: which of two routes you mean, which date counts, or whether
  accounts should also be analysed on their own.
- It leaves out money that would repeat. An account's balance isn't put next to its transactions,
  because adding it up there would count it once per transaction.
- It writes the SQL views and runs them as plain queries first, to check that no row is lost or
  repeated and totals don't change. It never creates anything in your database.

It is a starting design. It doesn't handle history (a customer who changes branch) or loading data.

## The problem it solves

One transaction can be disputed several times. Join the two tables, add up the amounts, and
disputed transactions are counted once per dispute. On the demo bank that gives 3,004,831.59
instead of 2,995,684.76: wrong by 0.3%, which nobody would notice.

The compiler follows three rules:

- a measure is added up from its own table, never from a joined one
- joins only go from many to one, so they never multiply rows
- measures from different tables are added up apart, then lined up by group

```
question ─► planner ─► structured query ─► compiler ─► SQL ─► two calculations ─► answer
            (rules  │   (no SQL)            (refuses           (withheld if
            or an   │                        double counting)   they disagree)
            AI)     └► AI writes SQL ─► Wren ─► double-counting check ─► answer, marked as calculated once
                              ▲
database ─► modeller ─► semantic model (YAML) ◄─ your decisions
```

## Results

The demo bank has 10 tables, no declared keys, broken references, inconsistent spelling and two
customers with the same name. Reference answers are separate SQL queries, not made by Tally.

**The same AI model, with and without Tally.** Gemini (`gemini-3.5-flash-lite`) reads the question
either way. In the first row Tally's compiler writes the SQL. In the second, Gemini writes it itself,
and is shown the messy spellings in the data. First run of each:

| | Held-out phrasings: right | wrong | no answer | Rough wording: right | wrong | Trick questions declined |
|---|---|---|---|---|---|---|
| Gemini through Tally | **37 of 38** | 0 | 1 | **16 of 16** | 0 | 17 of 18 |
| Gemini writing SQL | 25 of 38 | 12 | 1 | 13 of 16 | 3 | 14 of 18 |

The scoring is strict, so the misses need a closer look. In the held-out set, 4 of Gemini's 12 wrong answers are
reasonable: an extra column, or another way of writing a quarter. The other 8 give wrong or incomplete
figures. Three count money more than once: car loans come out at 11,764,312 instead of 1,158,367.
Others split "ATM", "atm" and " ATM " into separate groups.

Tally's one real mistake was a trick question. Asked for the average salary of customers, it averaged
transactions in the category "Salary". A
general rule against such stand-ins was added and everything run again: 18 of 18 trick questions declined, no wrong
figures, but it got a little more cautious. Held-out went to 36 of 38 with 2 unanswered, and rough
wording to 15 of 16, where the miss is the right answer with an extra column.

**Questions that aren't plain totals.** The version behind that table could only total things. Asked for
"an example of the transactions", it gave up. Tally was widened until it handled 20 such
questions, then 12 new ones were run once. "Fresh" is the fair score:

| | Fresh (12): right | wrong | no answer | The 20 used to develop it: right | wrong | no answer |
|---|---|---|---|---|---|---|
| Tally before, with Gemini | 1 | 3 | 8 | 1 | 7 | 12 |
| Tally now, with Gemini | **10** | 1 | 1 | **20** | 0 | 0 |
| Gemini writing SQL | 9 | 2 | 1 | 14 | 3 | 3 |

Gemini's own row is a little too low: its instructions said to decline "a change", meaning to the data, and
it declined three questions about growth. One more of its misses is arguable.

**Questions beyond Tally's format, through WrenAI.** 12 questions such as medians, running totals and "the
richest customer in each segment", written before any AI saw them, plus 3 trick questions. These use
`gemini-3.1-flash-lite`:

| | Right | Wrong | No answer | Trick questions declined |
|---|---|---|---|---|
| Tally with Wren, first run | **10 of 12** | 1 | 1 | 3 of 3 |
| Tally with Wren, after fixing what that showed | 12 of 12 | 0 | 0 | 3 of 3 |
| Gemini writing SQL | 10 of 12 | 2 | 0 | 3 of 3 |

So Wren doesn't make the AI much smarter here. What it adds is that unsafe or double-counting SQL never runs.

**Everything again on the current version**, also with `gemini-3.1-flash-lite`. These sets are no longer fresh,
so this shows that nothing broke, not how well it does on new questions:

| Held-out (38) | Rough wording (16) | Everyday (20) | Fresh (12) | Trick questions declined (24) |
|---|---|---|---|---|
| 37 | 15 | 20 | 12 | 22 |

The two misses are right figures with an extra column. Of the two trick questions it answered, one is fair now
that Tally can list records. The other is a real slip: asked for "sum of amounts", it chose transactions
instead of asking which amounts.

**Without AI.** The offline planner needs no key. First run of each set:

| Question set | Right | Wrong | Declined | Trick questions declined |
|---|---|---|---|---|
| Held-out phrasings (38 + 12) | 37 | 1 | 0 | 12 of 12 |
| Rough, natural wording (16 + 6) | 6 | 0 | 10 | 6 of 6 |

After fixing what those runs exposed: 38 of 38, and 8 of 16 with 8 declined. It is safe but strict:
it declines words it doesn't know ("how much have we *lent*"). On the 20 newer questions it gets 15 right
and declines 5.

A person then asked for "a transaction that fee is the highest" and got the total of all fees: "highest" had been
recognised and dropped. None of the sets had caught that. About 80 more wordings turned up several other
misreadings, such as "not at the ATM" read as "at the ATM", and the rules behind them were fixed. More may be left.

How to read this:

- It is a small test on one made-up database, and one small AI model. A stronger model would write
  better SQL. Claude hasn't been benchmarked.
- The questions were written alongside Tally, so expect lower scores on other people's.
- The modeller found all 11 relationships in the bank, and all 5 in a second, differently named
  shop database, with no false ones. On its first run it had missed one in the bank.

To repeat it: `python bench/run.py --split heldout --planner gemini --pace 5`. Add `--direct` for
Gemini writing SQL, and use `--split wild`, `everyday`,
`fresh` or `beyond` for the other sets. `--model` picks the Gemini model.

## How it is tested

- **Random databases.** Generated data and queries are run through the compiler and through a
  row-by-row evaluator in plain Python that shares no code with it. The results must match.
- **Random shops.** Untidy till exports are made up at random, and every report must match the same figure worked out
  in plain Python.
- **Sabotage.** `python tests/mutants.py` breaks the code in 40 ways and checks that the tests notice each one.
- **Exports from real tools.** `tests/test_exports.py` holds small files in the shape of Shopify, Square, QuickBooks, German
  invoice and till exports. Nearly every one is there because a file like it once gave a wrong figure.
- **Hostile SQL.** Writes, file reads, settings, unknown tables and joins that repeat money must all be
  refused, and sound SQL must get through with the same figures.
- **Live Postgres.** The same questions must give the same answers as the local copy, and writes
  must fail. Set `TALLY_TEST_POSTGRES` to run it.

```
pip install -e ".[dev]"
pytest
```

The WrenAI tests are skipped unless it is installed too: `pip install -e ".[dev,wren]"`.

## Limits

- Without an AI, a word Tally doesn't know gets a refusal that names the word. Expect that for some everyday phrasings.
- Without an AI, there are no running totals, medians or comparisons with the same month last year.
- Answers through Wren are calculated once. The checks catch unsafe SQL and double counting, not a
  misunderstood question, so read the sentence above the result.
- Without an AI it splits by one thing at a time: "sales by month and product" is declined.
- Amounts in several currencies aren't converted.
- Large files take a while: 100,000 lines take about 4 seconds to read on a small laptop.
- It isn't bookkeeping software. Don't file taxes from it.
- A list shows at most 2,000 records.
- Keys made of several columns aren't detected.
- The second calculation catches SQL and data problems. It can't catch a misread question, so each
  answer starts by saying how the question was understood.
- Postgres is queried live and profiled by scanning whole tables. It hasn't been tried on large ones.
- It is a single-user local app with no accounts or permissions.

## Layout

| | |
|---|---|
| `tally/files.py` | reads Excel and CSV files as people really have them |
| `tally/shop.py` | the reports for a business, their checks, and the offline reading of everyday questions |
| `tally/store.py` | keeps data, choices, saved questions and settings between visits |
| `tally/modeler.py` | finds keys, relationships, facts and data problems |
| `tally/model.py` | the semantic model and the query format |
| `tally/compiler.py` | query to SQL |
| `tally/proof.py` | the second calculation |
| `tally/explain.py` | the plain-English steps, and which SQL line belongs to which |
| `tally/schema.py` | the star and snowflake designs, their SQL and its checks |
| `tally/spelling.py` | typing mistakes, and matching names to the data |
| `tally/planner.py`, `tally/llm.py` | English to query: offline, and with Gemini or Claude |
| `tally/wren.py` | questions beyond the query format: WrenAI and the double-counting check |
| `tally/engine.py`, `tally/server.py`, `tally/web/` | the app |
| `bench/` | demo data, questions and scoring |

Fonts in `tally/web/fonts` are under the SIL Open Font License; the licences are next to them.
