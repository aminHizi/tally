"""Everyday ways of saying things, turned into the plain wording the reader knows. Only words change here, never figures."""
from __future__ import annotations

import re
from datetime import date

from .modeler import singular

MONTHS = "january february march april may june july august september october november december".split()
UNITS = r"week|month|quarter|year"
US = r"(?:we|i|you|us|things|business|the business|my business|our business|sales|my sales|our sales|trade|takings|the shop|the store|the cafe|the salon)"
FINE = r"(?:doing|going|done|do|been|looking|look|performing|perform|trading|selling)"


def everyday(text: str, today: date) -> str:
    """`text` is lower case, without punctuation, one space around every word."""
    def sub(pattern: str, by: str) -> bool:
        nonlocal text
        new = re.sub(pattern, by, text)
        changed, text = new != text, new
        return changed
    sub(r" (?:whats|what is) ", " what's ")
    sub(r" (jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)(?= )", lambda m: " " + next(x for x in MONTHS if x.startswith(m[1][:3])))
    sub(r" (?:year|month|week|quarter) to date ", lambda m: f" this {m[0].split()[0]} ")
    sub(r" (?:ytd) ", " this year ")
    sub(rf" (this {UNITS}) so far ", r" \1 ")
    sub(r" (?:so far this) (week|month|quarter|year) ", r" this \1 ")
    # "Better than last week", "on track to beat last month", "growth since last month"
    sub(rf" (?:am i|are we|will we|we)(?: be)? on (?:track|course|target) to (?:beat|match|pass|reach) (?:last|the previous) ({UNITS}) ", r" sales this \1 vs last \1 ")
    sub(rf" (?:did|have|are|is) {US} (?:{FINE} )?(?:any )?(?:better|worse|more|less|up|down) (?:this \w+ )?(?:than|on|from) (?:last|the previous) ({UNITS}) ", r" sales this \1 vs last \1 ")
    sub(rf" (?:percentage |percent |sales )*(?:growth|increase|change|difference) (?:since|on|from|vs|over|compared to|against) (?:last|the previous) ({UNITS}) ", r" sales this \1 vs last \1 ")
    sub(r" how (?:does|do|did|is|are|was|has|have) (.{3,60}?) (?:compare|comparing|stack up|measure up|look|do|doing|done)(?: up)?(?: to| with| against| vs| compared to| compared with)+ ", r" sales \1 vs ")
    sub(rf" (?:is|was) this ({UNITS}) (?:better|worse|up|down) (?:than|on) last(?: \1)? ", r" sales this \1 vs last \1 ")
    month = rf"(?:(?:{'|'.join(MONTHS)})(?: (?:19|20)\d\d)?)"
    sub(rf" how much (?:more|less|better|worse) (?:did|have) (?:we|i) (?:make|made|sell|sold|take|taken|earn|earned|do|done) (?:in )?({month}) (?:than|compared to|vs)(?: in)? ({month}) ",
        r" sales \1 vs \2 ")
    sub(rf" (?:did|have|was|is|were) (?:we |i |sales )?(?:make |made |sell |sold |take |taken |earn |do )?(?:more |better |busier |higher |up )?(?:in )?({month}) (?:more |better |busier |higher |up )?than(?: in)? ({month}) ",
        r" sales \1 vs \2 ")
    sub(rf" this ({UNITS}) (?:sales|takings|revenue|turnover) (?:to|with|and|vs|versus|against) (?:last|the previous)(?: \1)?(?= )", r" sales this \1 vs last \1")
    sub(r" (?:has|have|is|are|did) (.{2,40}?) (?:ordered|ordering|bought|buying|spent|spending|order|buy|spend) (?:less|more|fewer)(?: than (?:usual|before))?(?: lately| recently| these days| now)? $", r" \1 sales by month ")
    sub(rf"^ (?:is|are) (.{{2,40}}?) (?:sales )?(?:going |selling |doing )?(?:up|down|up or down|down or up|better|worse) (?:than|on) last ({UNITS}) $", r" \1 sales this \2 vs last \2 ")
    sub(r"^ (?:is|are) (.{2,40}?) (?:sales )?(?:going |selling |doing )?(?:up or down|down or up|growing|improving|declining) $", r" \1 sales by month ")
    sub(rf"^ how (?:is|are) (?:the |my |our )?(?!{US} )(.{{2,40}}?)(?: category| product)? (?:doing|going|selling|performing) $", r" \1 sales this month vs last month ")
    sub(rf" (?:give me a summary|summary|what happened|how did it go|how was it|a quick summary|overview)(?: of)?(?: the)? (last|this) ({UNITS}) ", lambda m: f" sales {m[1]} {m[2]} " if m[1] == "last" else f" sales this {m[2]} vs last {m[2]} ")
    sub(r" (?:what|how much) (?:did|does|do|has|have|is) (?:stripe|paypal|sumup|square|etsy|shopify|ebay|amazon|zettle|klarna|the card (?:machine|reader|company)) (?:cost|costs|charge|charged|taken?|took|taking|costing)(?: me| us)?(?: in fees)? ", " total fees ")
    sub(r" (?:the )?(?:most|best|biggest|highest)(?: \w+)? (?:we've|we have|i've|i have|we|i) (?:ever )?(?:taken|made|sold|took|had) in (?:a|one) (?:single )?day ", " best single day ")
    sub(r"^ (?:our |my |the )?(biggest|busiest|best|quietest|worst|slowest|lowest) day(?= (?!of the week)(?:in|of|this|last|ever)|\s$)", lambda m: f" {'worst' if m[1] in ('quietest', 'worst', 'slowest', 'lowest') else 'best'} single day")
    sub(r" (?:most|best|highest) (profitable|profit|margin) (products?|items?|services?|jobs?|customers?) ", r" best \2 by profit ")
    sub(r" (?:least|worst|lowest) (profitable|profit|margin) (products?|items?|services?|jobs?|customers?) ", r" worst \2 by profit ")
    sub(r" (?:top|biggest|big) spenders? ", " top customers ")
    sub(r" (?:what are |what do )?(?:people|customers|they) (?:are )?(?:buying|buy) (?:the )?most ", " best sellers ")
    sub(r" best selling thing ", " best selling product ")
    sub(r"^ (?:quarterly|monthly|weekly|yearly) (?:comparison|figures|numbers|totals|results) $", lambda m: f" sales by {dict(quarterly='quarter', monthly='month', weekly='week', yearly='year')[m[0].split()[0]]} ")
    sub(r" (?:much|what) (.{2,40}?) (?:spend|spends|pay|pays) on average ", r" average sale \1 ")
    sub(r" (?:for |on )?(?:the )?(?:weekday|day) before yesterday ", lambda m: (lambda d: f" {d.day} {MONTHS[d.month - 1]} {d.year} ")(date.fromordinal(today.toordinal() - 2)))
    sub(r" (?:is |are )?worth (?:the )?most(?: to (?:me|us))? ", " most ")
    sub(r" (?:in |during |over )?(?:the )?(?:spring|summer|autumn|fall|winter) \(?(?:from )?([a-z]+ (?:to|until|through|-) [a-z]+)\)? ", r" \1 ")
    sub(r" how (?:did|was|were|is) (?:the )?((?:last |this )?[a-z]+)(?: sales)?(?: go| doing| been)? (?:compared (?:to|with)|vs|versus|against) last \1(?= )", r" sales \1 compared to \1 last year")
    sub(r"^ how (?:did|was|were) (?:the )?([a-z]+(?: \d{4})?)(?: go| do| sales)? (?=compared (?:to|with)|vs|versus|against)", r" sales \1 ")
    sub(r" (?:what time(?: of day)?|when|at what time|which hour|what hour)(?: of the day)? (?:do|does|did) (?:we|i|it) sell (?:the )?most ([a-z' -]{3,40}?)(?= (?:in|on|last|this)|\s$)", r" sales of \1 by hour ")
    sub(r"^ what (?:sells|do we sell|sold)(?: best| well| most)? (?=(?:in the|before|after|on|at) )", " best sellers ")
    sub(r"^ what (?:do|does) (?:we|i|the shop) sell $", " list all products ")
    sub(r" how much of (?:my |our |the )?(?:sales|takings|revenue|turnover|income|money) (?:is|are|comes from|come from|was|were) ", " what percentage of sales is ")
    sub(r" (?:sales|takings|revenue) (?:minus|less|after|net of) (?:the )?refunds ", " sales ")
    sub(r" (?:am i|are we|do we|did we|have we|we) (?:losing|lose|lost) (?:on|to|in) discounts ", " total discounts ")
    sub(r" running total ", " total sales ")
    sub(r"^ (?:give me |show me |can i have )?(?:a |the )?(?:quick )?(?:summary|overview|round ?up)(?: please)? $", " sales this month vs last month ")
    sub(r" new year'?s? eve(?: day)? ", " 31 december ")
    sub(r"^ (.+?) (?:vs|versus|compared to|against) last (week|month|quarter|year) $", lambda m: f" {m[1]} this {m[2]} vs last {m[2]} " if not re.search(r" (?:this|last|so far|in|today|yesterday)\b", f" {m[1]}") else m[0])
    sub(r" (?:who are the |which |what )?first.?time (customers?|clients?|buyers?) ", r" new \1 ")
    sub(r" (?:what|which)(?: one)? (?:earns|makes|brings in|sells|takes) (?:me |us )?(?:the )?(more|most)(?: money)? ", r" which sells \1 ")
    sub(r" how many (?:tins|cans|bottles|bags|packs|packets|jars|cups|glasses|slices|sacks|kegs) of ", " how many ")
    sub(r" (?:did|do|have) (?:i|we) (?:work|worked|working)(?: for)? ", " ")
    sub(r" did (i|we) (?:invoice|bill|charge) (?=[a-z])(?!in |for |last |this |on )", r" did \1 sell to ")
    sub(r"^ (invoices|orders|jobs|bookings|appointments)(?: (?:sent|done|made|taken|issued|completed))?(?= (?:in|on|last|this|per|by|each|every|today|yesterday) )", r" how many \1")
    sub(r" (?:how much was |when was |what was )?(?:my |our |the )(?:last|latest|most recent) (?:job|sale|order|invoice|booking)(?: worth| for)? $", " last sale ")
    sub(r" (?:average|avg|mean) (?:price|amount|value|cost|charge|spend) (?:per|of an?|for an?|of each) (?:appointment|job|booking|sale|order|invoice|visit|customer visit|session) ", " average sale ")
    sub(r" what (?:do|did|have|am|are) (i|we) (?:spend|spent|spending) (?:the )?most(?: money)? on ", " expenses by category ")
    sub(r"^ (?:did|do) (?:i|we) (?:make|sell|take|earn|do) (?:more|better|less)(?: money)? (?=.* (?:or|than|vs|versus) )(?:(?:in|on|during) |(?=[a-z]+ to [a-z]+ (?:or|than) ))", " sales ")
    sub(r" (?:what|which) day of the week (?:do|does|did) (?:we|i|the shop) (?:get|have|take|see|make) (?:the )?most (orders|bookings|customers|sales|transactions) ", r" how many \1 by day of the week ")
    sub(r" (?:which|what) (?:products|items) (?:do|did) (?:people|customers|clients) (?:from|in) (.{2,25}?) (?:buy|order|like)(?: (?:the )?most)? ", r" best sellers in \1 ")
    def friday(m) -> str:
        """The day after the fourth Thursday of November."""
        def of(y):
            first = date(y, 11, 1).weekday()
            return date(y, 11, 1 + (3 - first) % 7 + 22)
        y = today.year if of(today.year) <= today else today.year - 1
        d = date.fromordinal(of(y - ("last year" in m[0])).toordinal() + (3 if "cyber" in m[0] else 0))
        return f" {d.day} {MONTHS[d.month - 1]} {d.year} "
    sub(r" (?:on )?(?:last |this )?(?:black friday|cyber monday)(?: day)?(?: last year)? ", friday)
    sub(r" (?:on )?christmas eve ", " 24 december ")
    sub(r" (?:on )?boxing day ", " 26 december ")
    sub(r" (?:on )?valentines? day ", " 14 february ")
    sub(r" (?:what|which) (?:sold|sells) (?:the )?(?:best|most) ", " best sellers ")
    sub(r" (?:discount|coupon|promo|voucher) codes? (?:cost|costs|costing)(?: me| us)? ", " total discounts ")
    sub(r" (?:which |what )(discount|coupon|promo|voucher) codes? (?:is |are |gets? |was |were )?(?:used (?:the )?most|(?:the )?most (?:popular|used))(?: often)? ", r" how many orders by \1 code ")
    sub(r" (shipping|delivery|tips?|gratuity) (?:income|revenue|money) ", r" \1 ")
    sub(r" how many (orders|sales|payments|transactions|bookings) (?:were|was|have been|got|did we|did i) (?:refunded|returned|refund) ", " how many refunds ")
    sub(r" active (customers|members|clients|buyers|users) ", r" \1 ")
    sub(r" (?:how many |which |who are the )?(?:members|customers|clients|people) (?:who |that )?(?:joined|signed up|started)(?= )", " new customers")
    sub(r" (?:do|did|are) (?:we|i) (?:do |did |take |make |sell )?(?:better|more|busier)(?: money)? (?:at|in|during|over) (?:the )?(?:lunch|lunchtime|morning|mornings|evening|evenings|afternoon|afternoons|breakfast)"
        r" (?:or|than) (?:at |in |during )?(?:the )?(?:lunch|lunchtime|morning|evening|afternoon|dinner|mornings|evenings|afternoons) ", " sales by hour ")
    sub(r" customers spend more in the morning or (?:the )?(?:afternoon|evening) ", " sales by hour ")
    sub(r" average number of (items|products|units) ", r" average \1 ")
    sub(r" (?:actually )?(?:get |got |been |was |were )?paid out(?: to (?:me|us))? ", " payout ")
    sub(r"^ (orders|invoices|jobs|bookings|appointments|transactions) (?=(?:from|for|to|by|with) )", r" how many \1 ")
    sub(r" (?:the )?(\d+|three|four|five|ten) (best|top|biggest|worst|highest|lowest|largest)(?= (?!orders|sales|invoices|days|transactions|jobs|bookings|unpaid|expenses|refunds))", lambda m: f" {'bottom' if m[2] in ('worst', 'lowest') else 'top'} {m[1]}")
    sub(r" (?:which|what) ([a-z ]{3,20}?) (?:do|did|does|are) (?:most of )?(?:my |our |the )?(?:most )?(orders|sales|customers|bookings|money|jobs) (?:mostly )?(?:come|coming|came) from ", lambda m: f" {'how many orders' if m[2] != 'money' else 'sales'} by {m[1]} ")
    sub(r" (?:which|what) ([a-z]{3,20}) (?:comes?|came|visits?|visited|is|are) (?:in |here |back )?(?:the )?most(?: often)? ", r" how many orders by \1 ")
    sub(r" (?:busiest|best|quietest) (?:night|evening)(?: of the week)? ", lambda m: f" {m[0].split()[0]} day of the week ")
    sub(r" (?:the )?average (?:check|ticket|tab|bill|cover|spend|transaction|basket)(?: size| value)?(?! per | [a-z]* customer) ", " average sale ")
    sub(r" (?:what|which) (?:time of day|time|hour)(?: of the day)? (?:do|does|did) (?:we|i) (?:do|get|make|have) (?:the )?most (?:business|sales|trade|money|customers) ", " busiest hour ")
    sub(r" (?:much )?(?:have |did |do )?(?:we |i )?(?:given|give|gave)(?: away| out)? (?:in|on|as) (?:coupons?|vouchers?|discount codes?|promos?|promo codes?) ", " total discounts ")
    def two_days(m) -> str:
        """ "This Saturday against last Saturday": the latest one, and the one before."""
        names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
        a = date.fromordinal(today.toordinal() - (today.weekday() - names.index(m[1])) % 7)
        b = date.fromordinal(a.toordinal() - 7)
        return f" sales {a.day} {MONTHS[a.month - 1]} {a.year} vs {b.day} {MONTHS[b.month - 1]} {b.year} "
    day_ = "((?:mon|tues|wednes|thurs|fri|satur|sun)day)"
    sub(rf" (?:did (?:we|i) (?:do|sell|take|make) (?:better|more|worse|less) |was |how (?:did|was) |sales |compare )?(?:on )?(?:this|last) {day_} (?:do |go )?(?:better |busier |worse |quieter )?"
        r"(?:than|vs|versus|against|and|to|with|compared (?:to|with)) (?:the )?(?:last|previous)(?: \1| one)(?: before)? ", two_days)
    sub(r" what (?:are|do|did) (?:people|customers|they) (?:buy|buying|order|ordering|bought|have)(?= (?:in|on|at|before|after|this|last|during) )", " best sellers ")
    sub(r" (?:what|which (?:products|items|things)) (?:don't|dont|do not|doesn't|aren't) (?:people|customers|they|anyone|anybody) (?:buy|buying|order|want|like)(?: much)? ", " worst sellers ")
    sub(r" most (?:common|frequent|usual) (?=(?:jobs?|products?|items?|services?|orders?|types?|treatments?|work|things?)\b)", " most popular ")
    sub(r" pays? (?:us |me )?(?:the )?(?:best|most) ", " sells best ")
    sub(r" (?:what|how much) (?:does|do|did|is) (?:the |an? |my |our )?(?:average|typical|usual) (?:customer|client|person|buyer|member|guest) (?:spend|pay|buy)(?: with (?:us|me))? ", " average spend per customer ")
    sub(r" (?:how many|which|what) (?:of (?:my|our) )?(?:buyers|customers|clients|people|members|guests) (?:have |has )?(?:come|came|comes|returned|ordered|bought|buy|order)(?: back)? again ", " how many repeat customers ")
    sub(r" (?:how many|which) (?:of (?:my|our) )?(?:buyers|customers|clients|people|members|guests) (?:have |has )?(?:come|came) back ", " how many repeat customers ")
    sub(r" (?:postage|p&p|delivery charges?|delivery fees?|shipping charges?|shipping fees?)(?= (?:did|have|do|income|this|last|in|for|by|total|charged|$))", " shipping")
    sub(r" credit (?:memos?|notes?) ", " refunds ")
    sub(r" (?:and )?(?:what|how much) (?:were|are|was|is) (?:they|it|those) (?:all )?worth ", " ")
    sub(rf" (?:is |was |are )?((?:this |last )?(?:{'|'.join(MONTHS)}|month)) (?:doing |going |looking |been |shaping up )*(?:any )?(?:better|worse|busier|higher|up|down) (?:than|on) (?:last )?((?:{'|'.join(MONTHS)}))(?: so far)? ",
        r" sales \1 vs \2 ")
    # The same time a year ago.
    if h := re.search(rf" (?:vs|versus|against|than|to|with|on|and) (?:the )?same (?:time|period|{UNITS}|day)s? last year ", text):
        base = re.search(rf" (?:this )({UNITS}) ", text[:h.start() + 1])
        named = re.search(rf" ({'|'.join(MONTHS)}) ", text[:h.start() + 1])
        if named:
            y = today.year - (MONTHS.index(named[1]) + 1 > today.month)
            text = f" sales {named[1]} {y} vs {named[1]} {y - 1} "
        else:
            text = f" sales this {base[1] if base else 'month'} vs a year ago "
    # "How's business?" is this month against last.
    if h := re.search(rf"^ (?:so )?how (?:are|is|were|was|did|have|has)? ?{US}(?: {FINE})*((?: .*)?) $", text):
        rest = h[1].strip()
        text = f" sales {rest} " if rest and rest not in ("now", "lately", "currently", "at the moment", "overall", "today so far") else " sales this month vs last month "
    if sub(rf"^ (?:is|are) (?:{US}) (?:going |doing |trending )?(?:up or down|down or up|growing|improving|declining|falling|rising|shrinking|picking up|slowing down)((?: .*)?) $", r" sales by month\1 "):
        pass
    sub(r" (?:what|which) should (?:we|i) (?:stop|quit) (?:selling|stocking|making) ", " worst sellers ")
    sub(r" (?:the )?(quietest|busiest|slowest) times?(?: of (?:the )?day)? ", r" \1 time of day ")
    sub(r" (?:what|which|when) (?:times?|hours?)(?: of (?:the )?day)? (?:is|are|do|was|were) (?:we |it |the shop )?(?:the )?(quietest|busiest|slowest) ", r" \1 time of day ")
    sub(r" (?:what|which|when)(?: days?)? (?:is|are|was|were) (?:we |my |our |the )*(quietest|busiest|slowest|best|worst) days? ", r" \1 day ")
    sub(r" (?:what|which) days? (?:is|are|was|were) (?:we |it |the shop )?(?:the )?(quietest|busiest|slowest) ", r" \1 day ")
    sub(r"^ when (?:are|is) (?:we|it|the shop) (?:the )?(busiest|quietest|slowest) $", r" \1 time of day ")
    sub(r" (busiest|quietest|slowest|best|worst) days ", r" \1 day ")
    if re.search(r" (?:ever|on record|of all time|so far|in history) ", text) and re.search(r" (?:busiest|quietest|best|worst|slowest) (?:\w+ )?day ", text):
        sub(r" (busiest|quietest|best|worst|slowest) (?:\w+ )?day ", r" \1 single day ")
        sub(r" (?:ever|on record|of all time|in history) ", " ")
    sub(r" (?:do|does|did|is|are|performs?) (?:the )?(better|best|worst|worse) ", lambda m: f" {'best' if m[1].startswith('be') else 'worst'} ")
    sub(r" (?:stopped|quit) (?:coming|visiting|ordering|buying|paying)(?: in)? ", " not seen ")
    sub(r" (?:been|come|came) (?:in|back|round|around)(?= .*(?:while|ages|long|week|month|year|recent|late|since|day))", " seen")
    sub(r" (?:don't|dont|didn't|did not|do not) (?:come|buy|order|visit)(?: in| here)? any ?more ", " not seen ")
    sub(r" lost customers ", " customers not seen ")
    sub(r" (?:member|members) of (?:staff|the team) | team members? ", " staff ")
    sub(r"^ (?:is|was|are) (.{3,60}?) (?:better|busier|higher|worse|quieter) (?:than|or) (.{3,60}?) $", r" \1 vs \2 ")
    sub(r" (?:brings?|brought) in (?:the )?most(?: money| sales)? ", " most ")
    sub(r" (?:the )?most money ", " most ")
    sub(r" (?:one-off|walk-in) ", " ")
    return re.sub(r"\s+", " ", text)


def name_forms(name: str) -> list[str]:
    """A stored name, and how it is likely to be typed."""
    forms = [name, name + "s", name + "es", name.removeprefix("the "), singular(name.split()[-1]) if " " not in name else name]
    return list(dict.fromkeys(forms + [x.replace("-", " ") for x in forms]))
