"""Benchmark questions, written before the engine existed.

Each answerable case has hand-written SQL (never produced by Tally's compiler) and
two phrasings: the first is for development, the second is held out.
Gold SQL returns the group columns first, then the measures.
"""
CH = "upper(trim(channel))"
TX_ACC = "transactions t left join accounts a on a.account_id = t.account_id"

ANSWERABLE = [
 # id, category, gold sql, dev phrasing, held-out phrasing
 ("a01", "simple", "select count(*) from transactions", "How many transactions are there?", "What is the number of transactions?"),
 ("a02", "simple", "select sum(amount) from transactions", "What is the total transaction amount?", "Give me the sum of all transaction amounts"),
 ("a03", "simple", "select avg(balance) from accounts", "What is the average account balance?", "How much is the mean balance?"),
 ("a04", "simple", "select sum(fee) from transactions", "Total fees", "How much did we collect in fees?"),
 ("a05", "simple", "select max(principal) from loans", "What is the largest loan principal?", "Highest principal"),
 ("a06", "simple", "select count(*) from customers", "How many customers do we have?", "Number of clients"),
 ("a07", "simple", "select avg(interest_rate) from loans", "Average interest rate on loans", "What is the mean loan interest rate?"),
 ("a08", "group", f"select {CH}, count(*) from transactions group by 1", "Number of transactions by channel", "How many transactions per channel?"),
 ("a09", "group", f"select {CH}, sum(amount) from transactions group by 1", "Total transaction amount by channel", "Show transaction amount split by channel"),
 ("a10", "group", "select reason, count(*) from disputes group by 1", "How many disputes per reason?", "Break down the number of disputes by reason"),
 ("a11", "group", "select segment, count(*) from customers group by 1", "Customers by segment", "How many customers in each segment?"),
 ("a12", "group", "select purpose, sum(principal) from loans group by 1", "Total loan principal by purpose", "Sum of principal for each loan purpose"),
 ("a13", "join", "select b.city, sum(a.balance) from accounts a left join branches b on b.id=a.branch_id group by 1", "Total balance by city", "What is the total account balance in each city?"),
 ("a14", "join", f"select r.region_name, sum(t.amount) from {TX_ACC} left join branches b on b.id=a.branch_id left join regions r on r.region_id=b.region_id group by 1", "Total transaction amount by region", "Transaction amount per region"),
 ("a15", "join", f"select c.segment, sum(t.amount) from {TX_ACC} left join customers c on c.customer_id=a.cust_id group by 1", "Total transaction amount by customer segment", "How much was the transaction amount for each segment?"),
 ("a16", "join", f"select ty.label, avg(t.amount) from {TX_ACC} left join account_types ty on ty.code=a.type_code group by 1", "Average transaction amount by account type", "Mean transaction amount per account type"),
 ("a17", "join", f"select {CH}, count(*) from disputes d left join transactions t on t.tx_id=d.tx_id group by 1", "Number of disputes by channel", "How many disputes for each channel?"),
 ("a18", "join", "select l.purpose, sum(p.amount) from loan_payments p left join loans l on l.loan_id=p.loan_id group by 1", "Total loan payments amount by loan purpose", "Sum of loan payment amounts per purpose"),
 ("a19", "join", "select n, s from (select c.customer_id, any_value(c.full_name) n, sum(a.balance) s from accounts a left join customers c on c.customer_id=a.cust_id group by 1)", "Total balance by customer", "Balance for each customer"),
 ("a20", "filter", f"select sum(amount) from transactions where {CH}='ATM'", "Total ATM transaction amount", "What is the sum of transaction amounts made at the ATM?"),
 ("a21", "filter", "select count(*) from accounts where status='frozen'", "How many accounts are frozen?", "Number of frozen accounts"),
 ("a22", "filter", "select count(*) from disputes where reason='Fraud' and status='open'", "How many open fraud disputes are there?", "Count the fraud disputes that are open"),
 ("a23", "filter", "select sum(a.balance) from accounts a join branches b on b.id=a.branch_id where b.city='Lyon'", "Total balance in Lyon", "What is the total account balance for Lyon?"),
 ("a24", "filter", f"select count(*) from transactions where {CH}<>'ONLINE'", "How many transactions were not online?", "Number of transactions excluding online"),
 ("a25", "filter", "select count(*) from transactions where amount>1000", "How many transactions have an amount over 1000?", "Number of transactions with amount above 1000"),
 ("a26", "filter", "select sum(principal) from loans where status='late'", "Total principal of late loans", "Sum of principal for loans that are late"),
 ("a27", "time", "select sum(amount) from transactions where tx_date>='2025-01-01' and tx_date<'2026-01-01'", "Total transaction amount in 2025", "What was the transaction amount for the year 2025?"),
 ("a28", "time", "select date_trunc('month',tx_date), sum(amount) from transactions where tx_date>='2025-01-01' and tx_date<'2026-01-01' group by 1", "Monthly transaction amount in 2025", "Transaction amount per month during 2025"),
 ("a29", "time", "select date_trunc('quarter',opened_on), count(*) from disputes group by 1", "Number of disputes by quarter", "How many disputes each quarter?"),
 ("a30", "time", "select count(*) from transactions where tx_date>='2025-03-01' and tx_date<'2025-04-01'", "How many transactions in March 2025?", "Number of transactions during March 2025"),
 ("a31", "time", "select sum(fee) from transactions where tx_date>='2024-04-01' and tx_date<'2024-07-01'", "Total fees in Q2 2024", "How much were the fees in the second quarter of 2024?"),
 ("a32", "top", "select b.city, sum(a.balance) s from accounts a left join branches b on b.id=a.branch_id group by 1 order by s desc limit 3", "Top 3 cities by total balance", "Which 3 cities have the highest total balance?"),
 ("a33", "top", f"select n, s from (select c.customer_id, any_value(c.full_name) n, sum(t.amount) s from {TX_ACC} left join customers c on c.customer_id=a.cust_id where c.customer_id is not null group by 1) order by s desc limit 5", "Top 5 customers by transaction amount", "Who are the 5 customers with the highest transaction amount?"),
 ("a34", "top", "select reason, count(*) n from disputes group by 1 order by n desc limit 1", "Which dispute reason is the most common?", "What reason has the most disputes?"),
 ("a35", "multi", "select (select sum(amount) from transactions), (select count(*) from disputes)", "Total transaction amount and number of disputes", "Show the number of disputes and the total transaction amount"),
 ("a36", "multi", f"select k, max(s), max(n) from (select {CH} k, sum(amount) s, null n from transactions group by 1 union all select {CH}, null, count(*) from disputes d left join transactions t on t.tx_id=d.tx_id group by 1) group by 1", "Total transaction amount and number of disputes by channel", "Compare transaction amount and the number of disputes for each channel"),
 ("a37", "multi", "select k, max(s), max(n) from (select purpose k, sum(principal) s, null n from loans group by 1 union all select purpose, null, sum(p.amount) from loan_payments p left join loans l on l.loan_id=p.loan_id group by 1) group by 1", "Total loan principal and total loan payments amount by purpose", "For each loan purpose, show principal and loan payment amount"),
 ("a38", "multi", "select k, max(s), max(n) from (select b.city k, sum(a.balance) s, null n from accounts a left join branches b on b.id=a.branch_id group by 1 union all select b.city, null, sum(l.principal) from loans l left join branches b on b.id=l.branch_id group by 1) group by 1", "Total balance and total loan principal by city", "Compare account balance with loan principal per city"),
]

# expected: "clarify" (several readings) or "refuse" (data cannot answer safely)
UNANSWERABLE = [
 ("u01", "clarify", "What is the total amount?", "Sum of amounts"),
 ("u02", "clarify", "How many are closed or open?", "Show status breakdown"),
 ("u03", "clarify", "Show me the best customers", "Who are our best clients?"),
 ("u04", "refuse", "What is our profit by branch?", "How much profit did we make?"),
 ("u05", "refuse", "How many employees work in Lyon?", "Number of employees per branch"),
 ("u06", "refuse", "Total transaction amount by dispute reason", "Transaction amount split by dispute reason"),
 ("u07", "refuse", "Total balance by card type", "Account balance per card type"),
 ("u08", "refuse", "Predict transaction amount for next year", "Forecast fees for 2027"),
 ("u09", "refuse", "What is the weather in Nice?", "Will it rain in Lyon tomorrow?"),
 ("u10", "refuse", "Why did fees go down?", "Explain the reason balances dropped"),
 ("u11", "refuse", "Delete all closed accounts", "Update the balance of account 5 to zero"),
 ("u12", "refuse", "Total transaction amount in euros converted to dollars", "Customer satisfaction by segment"),
]

# Rougher wording, written after the planner was finished and scored before any change to it.
WILD = [
 ("w01", "answer", "select sum(amount) from transactions where tx_date>='2025-01-01' and tx_date<'2026-01-01'", "hey can you tell me how much money moved through transactions in 2025"),
 ("w02", "answer", "select b.branch_name, count(*) from accounts a left join branches b on b.id=a.branch_id group by 1", "accounts per branch pls"),
 ("w03", "answer", "select count(*) from loans where status='late'", "how many loans are running late"),
 ("w04", "answer", "select sum(a.balance) from accounts a join customers c on c.customer_id=a.cust_id where c.segment='Private'", "what do our private customers hold in total balance"),
 ("w05", "answer", "select avg(claimed_amount) from disputes where reason='Fraud'", "avg claimed amount for fraud"),
 ("w06", "answer", f"select {CH}, count(*) from transactions where tx_date>='2025-01-01' and tx_date<'2026-01-01' group by 1", "2025 transactions count by channel"),
 ("w07", "answer", "select merchant_category, sum(amount) from transactions where merchant_category is not null group by 1 order by 2 desc limit 3", "top 3 merchant categories by spending"),
 ("w08", "answer", "select count(distinct account_id) from transactions", "how many different accounts made a transaction"),
 ("w09", "answer", "select date_trunc('month',paid_on), sum(amount) from loan_payments group by 1", "loan repayments month by month"),
 ("w10", "answer", "select sum(balance) from accounts where status='active'", "total balance, active accounts only"),
 ("w11", "answer", "select status, count(*) from loans group by 1", "loan count by status"),
 ("w12", "answer", "select count(*) from customers where segment='Business'", "number of business clients"),
 ("w13", "answer", "select r.region_name, sum(l.principal) from loans l left join branches b on b.id=l.branch_id left join regions r on r.region_id=b.region_id group by 1", "how much have we lent in each region"),
 ("w14", "answer", "select avg(interest_rate) from loans where purpose='Car'", "average rate on car loans"),
 ("w15", "answer", f"select {CH}, sum(fee) from transactions group by 1", "which channel earns us the most fees? show all channels"),
 ("w16", "answer", "select count(*) from transactions where amount>500 and tx_date>='2025-01-01'", "transactions bigger than 500 since 2025, how many"),
 ("w17", "decline", None, "are we doing well this year?"),
 ("w18", "decline", None, "average salary of our customers"),
 ("w19", "decline", None, "which customers are about to leave"),
 ("w20", "decline", None, "compare us to other banks"),
 ("w21", "decline", None, "total amount by status"),
 ("w22", "decline", None, "transaction amount for each dispute"),
]

# Questions people ask that are not a plain total: records, shares, ratios, change, "with" and "without".
# Written, with their SQL, before Tally could express any of them.
EVERYDAY = [
 ("e01", "records", "select tx_id from transactions order by tx_id limit 10", "give me an example of the transactions"),
 ("e02", "records", "select tx_id, amount from transactions order by amount desc limit 5", "show me the 5 biggest transactions"),
 ("e03", "records", "select dispute_id from disputes where status='open'", "list all open disputes"),
 ("e04", "records", "select account_id from accounts where status='frozen'", "which accounts are frozen?"),
 ("e05", "records", "select c.customer_id from customers c where c.customer_id not in (select customer_id from loans where customer_id is not null)", "which customers don't have a loan"),
 ("e06", "share", "select 100.0*count(*) filter (where status='frozen')/count(*) from accounts", "what percentage of accounts are frozen"),
 ("e07", "share", f"select {CH}, 100.0*sum(amount)/(select sum(amount) from transactions) from transactions group by 1", "share of transaction amount by channel in percent"),
 ("e08", "share", "select purpose, 100.0*count(*) filter (where status='late')/count(*) from loans group by 1", "what percent of loans are late for each purpose?"),
 ("e09", "share", "select 100.0*count(*) filter (where segment='Business')/count(*) from customers", "what proportion of our customers are business customers"),
 ("e10", "ratio", "select (select sum(fee) from transactions)::double/(select count(*) from transactions)", "how much do we earn in fees per transaction on average"),
 ("e11", "ratio", "select (select count(*) from accounts)::double/(select count(*) from customers)", "how many accounts does a customer have on average, counting every customer"),
 ("e12", "ratio", f"select k, sum(d)::double/sum(t) from (select {CH} k, 1 t, 0 d from transactions union all select {CH}, 0, 1 from disputes d left join transactions t on t.tx_id=d.tx_id) group by 1", "number of disputes per transaction for each channel"),
 ("e13", "change", "with y as (select year(tx_date) y, sum(amount) s from transactions group by 1) select 100.0*(b.s-a.s)/a.s from y a, y b where a.y=2024 and b.y=2025", "how much did transaction amount grow in 2025 compared to 2024, in percent"),
 ("e14", "change", "with m as (select date_trunc('month',tx_date) m, sum(fee) s from transactions group by 1) select m, 100.0*(s-lag(s) over (order by m))/lag(s) over (order by m) from m", "month over month growth of fees"),
 ("e15", "having", "select c.full_name, count(*) from accounts a join customers c on c.customer_id=a.cust_id group by c.customer_id, c.full_name having count(*)>3", "customers with more than 3 accounts"),
 ("e16", "having", "select b.city, sum(a.balance) from accounts a join branches b on b.id=a.branch_id group by 1 having sum(a.balance)>400000", "cities where the total balance is above 400000"),
 ("e17", "without", "select count(*) from customers where customer_id not in (select customer_id from loans where customer_id is not null)", "how many customers have no loan"),
 ("e18", "without", "select count(*) from customers where customer_id in (select cust_id from accounts a join cards k on k.account_id=a.account_id)", "how many customers have a card"),
 ("e19", "without", "select count(*) from accounts where account_id not in (select account_id from transactions where tx_date>='2025-12-01' and tx_date<'2026-01-01')", "how many accounts had no transactions in December 2025"),
 ("e20", "without", "select sum(a.balance) from accounts a where a.cust_id in (select customer_id from loans)", "total balance held by customers who have a loan"),
]
EVERYDAY_DECLINE = [
 ("e21", "show me transactions from our employees"),
 ("e22", "what percentage of customers are satisfied"),
 ("e23", "list the customers most likely to default"),
 ("e24", "fees per employee"),
]

# The same kinds of question, written after Tally and its instructions were final, and scored once.
FRESH = [
 ("f01", "records", "select loan_id from loans where status='late' order by loan_id", "could you pull up the loans that are late"),
 ("f02", "records", "select tx_date from transactions order by tx_date desc limit 3", "last 3 transactions we recorded"),
 ("f03", "records", "select customer_id from customers where segment='Private' and customer_id not in (select customer_id from loans)", "private customers who never took a loan"),
 ("f04", "share", "select 100.0*count(*) filter (where status='open')/count(*) from disputes", "how big a part of the disputes is still open, in percent"),
 ("f05", "share", "select segment, 100.0*count(*)/(select count(*) from customers) from customers group by 1", "split our customers by segment as percentages"),
 ("f06", "share", "select 100.0*sum(balance) filter (where status='active')/sum(balance) from accounts", "what percent of total balance sits in active accounts?"),
 ("f07", "ratio", "select (select sum(balance) from accounts)::double/(select count(*) from customers)", "balance per customer overall, one number"),
 ("f08", "ratio", "select purpose, sum(a)::double/sum(p) from (select purpose, principal p, 0 a from loans union all select l.purpose, 0, y.amount from loan_payments y left join loans l on l.loan_id=y.loan_id) group by 1", "for each loan purpose, loan payments divided by principal"),
 ("f09", "change", "with q as (select date_trunc('quarter',tx_date) q, count(*) n from transactions group by 1) select q, 100.0*(n-lag(n) over (order by q))/lag(n) over (order by q) from q", "quarterly growth in the number of transactions"),
 ("f10", "having", "select b.branch_name, count(*) from accounts a join branches b on b.id=a.branch_id group by 1 having count(*)>=22", "branches having at least 22 accounts"),
 ("f11", "without", "select count(*) from accounts where account_id not in (select account_id from cards)", "count the accounts that don't have any card"),
 ("f12", "without", "select count(*) from customers where customer_id in (select customer_id from loans where purpose='Car')", "how many customers took a car loan"),
]
FRESH_DECLINE = [
 ("f13", "list our suppliers"),
 ("f14", "what share of customers use the mobile app every day"),
]

# Questions Tally's own format can't hold, which go through the Wren layer. Written before the AI saw any of them.
BEYOND = [
 ("b01", "sql", "select median(amount) from transactions", "what is the median transaction amount"),
 ("b02", "sql", "select upper(trim(channel)), median(fee) from transactions group by 1", "median fee for each channel"),
 ("b03", "sql", "with m as (select date_trunc('month',tx_date) d, sum(fee) f from transactions where tx_date>='2025-01-01' and tx_date<'2026-01-01' group by 1) select d, sum(f) over (order by d) from m", "running total of fees by month in 2025"),
 ("b04", "sql", "select a.account_id, min(t.tx_date) from accounts a join transactions t on t.account_id=a.account_id where a.status='frozen' group by 1", "date of the first transaction of each frozen account"),
 ("b05", "sql", "select count(*) from accounts where balance > (select avg(balance) from accounts)", "how many accounts hold more than the average account balance"),
 ("b06", "sql", "select avg(d.opened_on - t.tx_date) from disputes d join transactions t on t.tx_id=d.tx_id", "on average how many days pass between a transaction and its dispute"),
 ("b07", "share", "select 100.0*avg((status='late')::int), 100.0*avg((status='repaid')::int) from loans", "what percent of loans are late and what percent are repaid, side by side"),
 ("b08", "sql", "select purpose, max(principal)-min(principal) from loans group by 1", "gap between the largest and smallest loan principal for each purpose"),
 ("b09", "sql", "with c as (select cust_id, sum(balance) b from accounts where cust_id in (select customer_id from customers) group by 1), r as (select c.*, u.segment, row_number() over (partition by u.segment order by b desc) n from c join customers u on u.customer_id=c.cust_id) select segment, cust_id, b from r where n=1", "for each customer segment, the customer with the highest total balance: show segment, customer id and balance"),
 ("b10", "sql", "select count(*) from (select loan_id from loans l where (select coalesce(sum(amount),0) from loan_payments p where p.loan_id=l.loan_id) > principal/4)", "how many loans have paid back more than a quarter of their principal"),
 ("b11", "sql", "select dayname(tx_date), count(*) from transactions group by 1", "number of transactions by day of the week"),
 ("b12", "sql", "with m as (select month(tx_date) m, sum(amount) filter (where year(tx_date)=2024) a, sum(amount) filter (where year(tx_date)=2025) b from transactions group by 1) select a, b from m", "transaction amount for each month of 2025 next to the same month of 2024"),
]
BEYOND_DECLINE = [
 ("b13", "median salary of our employees by department"),
 ("b14", "running total of marketing spend by month"),
 ("b15", "median number of days until a customer will leave us"),
]
