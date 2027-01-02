"""The two sample reports on flograph.org: the one of the readme's pictures, and
a busy one of the same coffee shops, with every day, product, cost and comment
behind them.

    python scripts/site_report.py            # renews both in site/

The busy one's flow is made here out of flograph's own steps, and flograph
saves the pages. Its figures are made up, and add up to the same year as
readme_shots.orders().
Nothing real is touched: it all happens in a throwaway folder.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import math
import os
import sys
import tempfile
from pathlib import Path

import readme_shots
from readme_shots import ROOT, SHOPS, TARGETS, orders

SITE = ROOT / "site"
THEME = "Midnight"
COLOURS = {"Harbour": "#4cc3ff", "Old Town": "#ff7d9c", "Station": "#ffc25c",
           "University": "#58dba0"}
SPENT = {"Wages": "#4cc3ff", "Coffee, milk and food": "#ffc25c",
         "Rent": "#ff7d9c", "Energy": "#58dba0", "Everything else": "#b79bff"}
KINDS = {"Coffee": "#4cc3ff", "Food": "#ffc25c", "Beans": "#b79bff"}
# one page at a time, so a page's heading is its title
STYLE = """
h2, h3 { font-size: 20px; letter-spacing: -0.01em; text-transform: none;
         color: #ffffff; margin: 4px 0 8px !important; }
td > p > img { width: 100% !important; height: auto !important; }
"""
WEEK = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday",
        "Sunday")

# what sells: its share of the group's orders, its price beside the others',
# and how much more of it goes in summer
MENU = {
    "Coffee": {"Flat white": (28, 1.05, 0), "Latte": (24, 1.1, 0),
               "Americano": (17, .88, 0), "Cappuccino": (14, 1.08, -.1),
               "Iced latte": (9, 1.2, .9), "Espresso": (8, .68, 0)},
    "Food": {"Toastie": (27, 1.32, -.15), "Croissant": (26, .66, 0),
             "Banana bread": (19, .74, 0), "Soup": (12, 1.18, -.75),
             "Salad": (16, 1.28, .6)},
    "Beans": {"House blend": (62, .9, 0), "Single origin": (38, 1.17, 0)}}
# how busy each weekday is, Monday first, and each hour from 7
DAYS = {"Harbour": (.8, .8, .85, .9, 1.05, 1.5, 1.45),
        "Old Town": (.85, .9, .95, 1, 1.15, 1.45, .8),
        "Station": (1.25, 1.3, 1.3, 1.25, 1.1, .5, .3),
        "University": (1.15, 1.2, 1.2, 1.15, 1, .7, .6)}
HOURS = {"Harbour": (1, 3, 6, 9, 11, 12, 11, 10, 9, 7, 4),
         "Old Town": (2, 5, 8, 10, 11, 12, 10, 8, 7, 5, 3),
         "Station": (14, 17, 11, 6, 5, 7, 6, 5, 7, 11, 8),
         "University": (1, 4, 9, 12, 11, 13, 10, 9, 8, 5, 2)}
# a month's rent, and its wages in a usual one
FIXED = {"Harbour": (1350, 2420), "Old Town": (1100, 2060),
         "Station": (1180, 1560), "University": (690, 1520)}
COMMENTS = (
    ("Harbour", 1, 4, "Coffee", "Best flat white on the front, even in January."),
    ("Harbour", 4, 5, "Service", "Remembered my order from last summer."),
    ("Harbour", 5, 4, "Food", "The banana bread sells out by three. Bake more!"),
    ("Harbour", 6, 3, "Queue", "Lovely place, but the queue went out of the door."),
    ("Harbour", 7, 2, "Queue", "Waited twenty minutes on a Saturday."),
    ("Harbour", 7, 5, "Coffee", "Iced latte by the water. Nothing better."),
    ("Harbour", 8, 3, "Queue", "Two tills in August, please."),
    ("Harbour", 8, 4, "Food", "Good salads, and they were quick about it."),
    ("Harbour", 10, 5, "Service", "Kind staff, and a bowl of water for the dog."),
    ("Harbour", 12, 4, "Coffee", "Warm, calm and open when the others weren't."),
    ("Old Town", 2, 5, "Coffee", "They let you taste the beans before you buy."),
    ("Old Town", 3, 4, "Food", "Proper toasties."),
    ("Old Town", 4, 3, "Price", "Nice, but two coffees and a cake add up."),
    ("Old Town", 6, 4, "Service", "Never rushed, never rushed out."),
    ("Old Town", 7, 3, "Price", "Prices went up again in July."),
    ("Old Town", 9, 5, "Coffee", "The single origin is worth the detour."),
    ("Old Town", 10, 4, "Food", "Soup of the day was leek. More of that."),
    ("Old Town", 11, 5, "Service", "Found my scarf and kept it for a week."),
    ("Station", 1, 4, "Service", "In and out in three minutes, every morning."),
    ("Station", 2, 5, "Service", "They start my americano when they see me."),
    ("Station", 3, 4, "Coffee", "Strong, hot and ready before the 7:42."),
    ("Station", 5, 2, "Seats", "Nowhere to sit if your train is late."),
    ("Station", 6, 4, "Food", "Croissants still warm at seven."),
    ("Station", 9, 3, "Seats", "One more bench would do it."),
    ("Station", 10, 5, "Service", "Fastest coffee in town."),
    ("Station", 11, 4, "Coffee", "Good espresso for a station. Good anywhere."),
    ("University", 1, 4, "Price", "The student price saves my week."),
    ("University", 2, 3, "Seats", "Full from ten to three. Bring a friend to hold a table."),
    ("University", 3, 5, "Food", "Toastie, coffee, library. Sorted."),
    ("University", 5, 4, "Service", "Stayed open late through the exams. Thank you."),
    ("University", 7, 2, "Hours", "Closed at two in July without a sign."),
    ("University", 8, 3, "Hours", "Quiet, which I liked. Shut early, which I didn't."),
    ("University", 10, 5, "Coffee", "Better than the machine, and cheaper."),
    ("University", 11, 4, "Seats", "More sockets than last year."))


def split(total: int, weights: list) -> list:
    """`total` shared out by `weights` in whole numbers that add up to it."""
    whole = sum(weights)
    shares = [total * weight / whole for weight in weights]
    out = [int(share) for share in shares]
    for at in sorted(range(len(out)), key=lambda i: out[i] - shares[i])[
            :total - sum(out)]:
        out[at] += 1
    return out


def sold() -> list:
    """(date, shop, group, item, orders, revenue) for every day of the year."""
    rows = []
    for row in csv.DictReader(io.StringIO(orders())):
        first = dt.date.fromisoformat(row["month"])
        shop, group = row["shop"], row["product"]
        warm = math.cos((first.month - 7) * math.pi / 6)
        items = {name: share * (1 + swing * warm) for name, (share, _, swing)
                 in MENU[group].items()}
        days = []
        while first.month == int(row["month"][5:7]):
            wave = 1 + .09 * math.sin(first.toordinal() * 1.7 + len(shop))
            days.append((first, DAYS[shop][first.weekday()] * wave))
            first += dt.timedelta(days=1)
        counts = split(int(row["orders"]), list(items.values()))
        money = split(int(row["revenue"]), [
            count * MENU[group][name][1] for name, count in
            zip(items, counts)])
        for turn, name in enumerate(items):
            weights = [weight * (1 + .2 * math.sin(3 * at + 2 * turn))
                       for at, (_, weight) in enumerate(days)]
            by_day = split(counts[turn], weights)
            for (day, _), count, taken in zip(
                    days, by_day, split(money[turn], by_day)):
                if count:
                    rows.append((day, shop, group, name, count, taken))
    return rows


def files() -> dict:
    """The four files the flow reads, by name."""
    rows = sold()
    taken, by_week = {}, {}
    for day, shop, _, _, count, money in rows:
        taken[shop, day.month] = taken.get((shop, day.month), 0) + money
        at = shop, day.weekday()
        by_week[at] = by_week.get(at, 0) + count
    hours = [(shop, WEEK[day], f"{7 + at:02}:00", count)
             for shop in SHOPS for day in reversed(range(7)) for at, count in enumerate(
                 split(by_week[shop, day], list(HOURS[shop])))]
    costs, stars = [], []
    for shop, (rent, wages) in FIXED.items():
        for month in range(1, 13):
            money = taken[shop, month]
            year = sum(taken[shop, m] for m in range(1, 13)) / 12
            cold = 1 + .35 * math.cos((month - 1) * math.pi / 6)
            for kind, cost in (
                    ("Wages", wages * (.72 + .28 * money / year)),
                    ("Coffee, milk and food", money * .27),
                    ("Rent", rent), ("Energy", rent * .17 * cold + 60),
                    ("Everything else", 85 + money * .021)):
                costs.append((f"2026-{month:02}-01", shop, kind, round(cost)))
            busy = money / year
            score = {"Harbour": 4.5, "Old Town": 4.35, "Station": 4.2,
                     "University": 4.1}[shop] - .55 * max(0, busy - 1.05)
            if shop == "University" and month in (7, 8):
                score -= .5
            score += .07 * math.sin(month * 2 + len(shop))
            stars.append((f"2026-{month:02}-01", shop, round(score, 2),
                          round(18 + 14 * busy)))
    told = [(f"2026-{month:02}-01", shop, given, about, words)
            for shop, month, given, about, words in COMMENTS]

    def text(head, body) -> str:
        out = io.StringIO()
        csv.writer(out, lineterminator="\n").writerows([head, *body])
        return out.getvalue()
    return {
        "sold": text(("date", "shop", "group", "item", "orders", "revenue"),
                     rows),
        "hours": text(("shop", "weekday", "hour", "orders"), hours),
        "costs": text(("month", "shop", "cost", "amount"), costs),
        "ratings": text(("month", "shop", "rating", "answers"), stars),
        "comments": text(("month", "shop", "stars", "about", "comment"), told),
        "targets": text(("shop", "target"), TARGETS.items())}


SHOP_WORDS = {
    "Harbour": "The biggest of the four, and the one the visitors find. "
               "Summer makes its year, and its longest queues.",
    "Old Town": "Steady from autumn to spring, with the best-known beans. "
                "Saturday is its day.",
    "Station": "The commuters' shop. Nearly a third of its orders are in before "
               "nine, and its weekends are quiet.",
    "University": "Full in term time. In July and August the students are "
                  "gone, and it costs more to open than it takes."}

SHOP_PAGE = """### {shop}

{words}

```columns 1 1 1
![[{shop} revenue|width=100%]]

---

![[{shop} against target|width=100%]]

---

![[{shop} rating|width=100%]]
```

::: tabs {shop}
== Takings and costs
![[{shop} by month|live|ratio=3.2]]
== What it sells
![[{shop} menu|live|ratio=3.2]]
== Its week
![[{shop} hours|live|ratio=3.2]]
== Best days
![[{shop} best days|live|rows=10]]
:::
"""

REPORT = """# Coffee shops in detail

Four shops, one year, every cup. Pick a section above or a page on the left:
each opens on its own, so there is nothing to scroll past.

```columns 1 1 1 1
![[Revenue card|width=100%]]

---

![[Orders card|width=100%]]

---

![[Profit card|width=100%]]

---

![[Rating card|width=100%]]
```

```columns 2 1
![[Revenue by shop|live|ratio=2.1]]

---

![[What they buy|live|ratio=1.05]]
```

![[The four shops|live|rows=all]]

> The best day was **![[Best day]]**, when the four shops took **£![[Best day's takings]]**.

## Sales

From May to September, Saturday is the busiest day. Sunday is the quietest in
every month but July. Below is a usual day's takings, for each weekday and month.

![[Weekdays by month|live|ratio=2.9]]

### Month by month

::: tabs Sales
== What they sold
![[Revenue by group|live|ratio=2.7]]
== Share of each shop
![[Share by shop|live|ratio=2.7]]
== In figures
![[Shop by month|live|rows=all]]
:::

### Day by day

Every day of the year, in pounds. Drag across a few weeks to look closer, and
double-click to come back.

![[Every day|live|ratio=2.1]]

### Hour by hour

The darker the square, the quieter the hour.

::: tabs Shop
== All four
![[All hours|live|ratio=2.7]]
== Harbour
![[Harbour hours|live|ratio=2.7]]
== Old Town
![[Old Town hours|live|ratio=2.7]]
== Station
![[Station hours|live|ratio=2.7]]
== University
![[University hours|live|ratio=2.7]]
:::

### A usual week

```columns 1 1
![[Takings by weekday|live|ratio=1.5]]

---

![[The shape of a week|live|ratio=1.5]]
```

## Shops

How far each one got towards its target for the year.

```columns 1 1 1 1
![[Harbour target|width=100%]]

---

![[Old Town target|width=100%]]

---

![[Station target|width=100%]]

---

![[University target|width=100%]]
```

![[What each shop sells|live|ratio=3.2]]

%SHOPS%

## Products

Thirteen things on the menu. Flat white earns the most, and toasties earn more
than any other food.

![[Thirteen products|live|ratio=2.3]]

### The menu

Click a group to go into it, and its name at the top to come back.

![[The menu|live|ratio=2.4]]

### Every product

![[Products|live|rows=all]]

### Through the seasons

```columns 1 1
![[Warm and cold|live|ratio=1.5]]

---

![[Price and popularity|live|ratio=1.5]]
```

## Money

![[Taken, spent and left|live|ratio=2.9]]

Wages take the most, then what goes into the cups and onto the plates. Rent is
the same however quiet the month: in July and August the University makes a
loss.

### Where it goes

```columns 1 1
![[Costs by month|live|ratio=1.25]]

---

![[Costs by shop|live|ratio=1.25]]
```

Click a shop in the ring to see only its costs.

### What is left

Profit is what a shop takes, less its five costs.

![[Profit by month|live|ratio=3]]

![[Profit|live|rows=all]]

::: details What counts as a cost
Wages, rent and energy, what goes into the coffee and the food, and everything
else: cups, card fees, repairs. Tax isn't in it.
:::

## Customers

```columns 1 1
![[Average rating|live|ratio=1.5]]

---

![[What they write about|live|ratio=1.5]]
```

### Ratings

![[Ratings by month|live|ratio=3]]

::: details How the ratings are asked for
A card on the table with five stars on it. A month's rating is the average of
the cards handed in.
:::

### What they said

Type in the box to search, for instance `queue` or `croissant`.

![[Comments|search|rows=14]]

## All the figures

### Month, shop and group

Click a shop to open it, and **Expand all** to open them all.

![[Every month|live|rows=18]]

### Where they come from

::: details The files|open
Six files: what was sold each day, the orders by hour, the costs, the ratings,
the comments and the targets. The shops are made up, and so is every figure.
:::

::: details The steps
Each chart and table is a step in flograph. They read the files, add them up
and draw them, and run again when a file changes.
:::

::: details This page
One file, saved by flograph. It opens in any browser, needs no internet, and
can be sent by email.
:::
"""


def build(registry, folder: Path):
    """The flow, with the report and the step that saves it."""
    import json

    from flograph.core.graph import Graph, Page
    from flograph.core.web_layout import WebSettings
    from flograph.ui.report.css_themes import LIVE_THEMES

    paths = {}
    for name, text in files().items():
        paths[name] = folder / f"{name}.csv"
        paths[name].write_text(text, encoding="utf-8")
    graph = Graph()
    rows = {}

    def add(type_id, called, column, /, *above, **params):
        node = graph.add_node(registry.instantiate(f"flograph.{type_id}"))
        graph.set_label(node.id, called)
        row = rows[column] = rows.get(column, -1) + 1
        graph.move_node(node.id, (column * 260, row * 210))
        for name, value in params.items():
            graph.set_param(node.id, name, value)
        for port, source in zip(node.spec.inputs, above):
            if source is not None:
                graph.connect(source.id, source.spec.outputs[0].name,
                              node.id, port.name)
        return node

    def read(name, **params):
        return add("io.read_csv", f"Read {name}", 0,
                   path=str(paths[name]), **params)

    def group(called, above, by, *results):
        return add("transform.group_by", called, 2, above, by=by,
                   results="\n".join(results))

    def keep(above, shop):
        return add("transform.filter_rows", f"Only {shop}", 1, above,
                   column="shop", match="equals", value=shop)

    def chart(called, above, kind, **params):
        colours = {"shop": COLOURS, "group": KINDS}.get(params.get("color"))
        if colours:
            params["color_map_json"] = json.dumps(colours)
        return add("viz.show_plotly", called, 4, above, **{
            "kind": kind, "hide_legend_title": True, "legend_pos": "top",
            "axis_titles": "hide both", "margin": "60,20,40,30",
            "color_sequence": "Safe", **params})

    def table(called, above, *rules, **params):
        return add("viz.show_table", called, 4, above,
                   format_rules="\n".join(rules), **params)

    look = add("viz.visual_style", "Card colours", 3, theme="dark",
               bg="#111830", surface="#111830", fg="#ffffff", muted="#8491b3",
               border="#111830", accent="#22d3ee", radius="0", shadow="off")

    def card(called, above, column, label, fmt, how="Sum", **params):
        return add("viz.sparkline_card", called, 4, above, look,
                   column=column, aggregation=how, label=label, format=fmt,
                   order_by="month", width=280, height=130, **params)

    sales = read("sold", parse_dates="date")
    hours = read("hours")
    costs = read("costs", parse_dates="month")
    stars = read("ratings", parse_dates="month")
    told = read("comments", parse_dates="month")
    goals = read("targets")
    dated = add("transform.date_part", "Month", 1, sales, column="date",
                part="start of month", output_column="month")
    named = add("transform.date_part", "Weekday", 1, sales, column="date",
                part="day of week", extra_parts="day name")

    # ---- the first page
    months = group("All by month", dated, "month", "revenue = sum of revenue",
                   "orders = sum of orders")
    spent = group("All costs by month", costs, "month",
                  "costs = sum of amount")
    left = add("transform.expression", "All profit", 3, add(
        "transform.join", "Add costs", 2, months, spent, on="month"),
        expressions="profit = revenue - costs")
    rated = group("All ratings by month", stars, "month",
                  "rating = mean of rating")
    card("Revenue card", months, "revenue", "Revenue", "£,.0f")
    card("Orders card", months, "orders", "Orders", ",.0f")
    card("Profit card", left, "profit", "Profit", "£,.0f")
    card("Rating card", rated, "rating", "Rating out of 5", ".2f", "Average")

    by_shop = group("By shop", sales, "shop", "revenue = sum of revenue",
                    "orders = sum of orders")
    shop_costs = group("Costs by shop, added up", costs, "shop",
                       "costs = sum of amount")
    shop_stars = group("Ratings by shop", stars, "shop",
                       "rating = mean of rating")
    shop_months = group("Shops by month", dated, "month, shop",
                        "revenue = sum of revenue", "orders = sum of orders")
    numbered = add("transform.date_part", "Month's number", 3, shop_months,
                   column="month", part="month", output_column="no")
    wide = add("transform.pivot", "A column a month", 3, numbered,
               index="shop", columns="no", values="revenue",
               headers="values only", order="sorted")
    joined = by_shop
    for other, called in ((goals, "With targets"), (shop_costs, "With costs"),
                          (shop_stars, "With ratings"), (wide, "With months")):
        joined = add("transform.join", called, 3, joined, other, on="shop")
    whole = add("transform.expression", "Work out the rest", 3, joined,
                expressions="against = revenue / target - 1\n"
                "profit = revenue - costs\nmargin = profit / revenue\n"
                "Revenue = revenue\nCosts = costs\nProfit = profit")
    table("The four shops", whole, "shop label Shop",
          "revenue label Revenue", "revenue format £,.0f", "revenue bar #4cc3ff",
          "revenue width 170", "trend label \"January to December\"",
          "trend spark area #22d3ee smooth high #58dba0 low #ff7d9c 150px "
          "from 1..12 hide", "trend width 190",
          "against label \"Against target\"", "against format +.1%",
          "against >= 0 => fg #58dba0, bold",
          "against < 0 => fg #ff7d9c, bold",
          "orders label Orders", "orders format ,.0f",
          "profit label Profit", "profit format £,.0f",
          "margin label Margin", "margin format .1%",
          "rating label Rating", "rating format .2f",
          "hide target, costs, Revenue, Costs, Profit", width=900, height=200,
          sort="revenue", sort_dir="descending")

    days = group("By day", sales, "date", "revenue = sum of revenue")
    best = add("transform.sort", "Best first", 3, days, by="revenue",
               descending=True)
    add("viz.card", "Best day", 4, best, column="date", aggregation="First",
        format="%A %d %B")
    add("viz.card", "Best day's takings", 4, best, column="revenue",
        aggregation="First", format=",.0f")

    # ---- sales
    chart("Revenue by shop", shop_months, "line", x="month", y="revenue",
          color="shop", markers=True, hovermode="x unified", y_format=",.0f")
    groups = group("Groups by month", dated, "month, group",
                   "revenue = sum of revenue")
    chart("Revenue by group", groups, "bar", x="month", y="revenue",
          color="group", barmode="stack", y_format=",.0f")
    chart("Share by shop", shop_months, "area", x="month", y="revenue",
          color="shop", groupnorm="percent")
    shop_days = group("Shops by day", sales, "date, shop",
                      "revenue = sum of revenue")
    chart("Every day", shop_days, "area", x="date", y="revenue", color="shop",
          facet_row="shop", y_format=",.0f", legend="hide",
          layout_json=json.dumps({"annotations": [
              {"text": f"<b>{shop}</b>", "x": .005, "y": 1 - .2575 * at,
               "xref": "paper", "yref": "paper", "xanchor": "left",
               "yanchor": "top", "textangle": 0,
               "showarrow": False}
              for at, shop in enumerate(SHOPS)]}))
    chart("What they buy", group("By group", sales, "group",
                                 "revenue = sum of revenue"),
          "pie", names="group", values="revenue", color="group", hole=.6,
          font_size=20,
          margin="10,10,40,30")
    by_weekday = add("transform.sort", "Monday on top", 3, group(
        "A usual day", add(
            "transform.date_part", "Weekday and month", 3, days, column="date",
            part="day of week", extra_parts="day name\nmonth\nmonth name"),
        "date.day_of_week, date.month, date.day_name, date.month_name",
        "revenue = mean of revenue"), by="date.day_of_week", descending=True)
    chart("Weekdays by month", by_weekday, "density_heatmap",
          x="date.month_name", y="date.day_name", z="revenue", histfunc="sum",
          color_scale="Viridis", hide_colorbar=True, margin="90,20,30,30")
    table("Shop by month", add(
        "transform.pivot", "A column a shop", 3, add(
            "transform.date_part", "Name the month", 3, shop_months,
            column="month", part="month name", output_column="name"),
        index="month, name", columns="shop", values="revenue",
        headers="values only"), "hide month", "name label Month",
        "Harbour, \"Old Town\", Station, University format £,.0f",
        "Harbour, \"Old Town\", Station, University total sum",
        *(f'"{shop}" bar {colour}' for shop, colour in COLOURS.items()),
        width=800, height=420)

    def heat(called, above):
        return chart(called, above, "density_heatmap", x="hour", y="weekday",
                     z="orders", histfunc="sum", color_scale="Viridis",
                     hide_colorbar=True, margin="90,20,30,30")
    heat("All hours", hours)
    week = group("Shops by weekday", named, "date.day_of_week, date.day_name, shop",
                 "revenue = sum of revenue")
    chart("Takings by weekday", week, "bar", x="date.day_name", y="revenue",
          color="shop", barmode="stack", y_format=",.0f")
    chart("The shape of a week", week, "line_polar", r="revenue",
          theta="date.day_name", color="shop", line_close=True,
          margin="40,40,70,40", font_size=14, layout_json=json.dumps(
              {"polar": {"bgcolor": "#111830",
                         "angularaxis": {"gridcolor": "#2a3760"},
                         "radialaxis": {"gridcolor": "#2a3760",
                                        "showticklabels": False}}}))

    # ---- each shop
    cost_months = group("Shop costs by month", costs, "month, shop",
                        "costs = sum of amount")
    both = add("transform.expression", "Shop profit", 3, add(
        "transform.join", "Shops with costs", 2, shop_months, cost_months,
        on="month, shop"), expressions="profit = revenue - costs\n"
        "Revenue = revenue\nCosts = costs\nProfit = profit")
    menu = group("Shops by product", sales, "shop, group, item",
                 "revenue = sum of revenue", "orders = sum of orders")
    sorted_days = add("transform.sort", "Best days first", 3, group(
        "Each day", add("transform.date_part", "Name the day", 1, sales,
                        column="date", part="day name", label_format="%d %B"),
        "date, date.day_name.label, date.day_name, shop", "revenue = sum of revenue",
        "orders = sum of orders"), by="revenue", descending=True)
    for shop, colour in COLOURS.items():
        mine = keep(both, shop)
        card(f"{shop} revenue", mine, "revenue", "Revenue", "£,.0f")
        reached = add("viz.card", f"{shop} year", 3, keep(by_shop, shop),
                      column="revenue", format=",.0f")
        for called, label in ((f"{shop} against target", "Target reached"),
                              (f"{shop} target", shop)):
            add("viz.goal_card", called, 4, reached, None, look,
                mode="progress", label=label, target=TARGETS[shop],
                comparison_label="target", format="£,.0f", width=280,
                height=130)
        card(f"{shop} rating", keep(stars, shop), "rating", "Rating out of 5",
             ".2f", "Average")
        long = add("transform.unpivot", f"{shop} in rows", 3, mine,
                   id_columns="month", value_columns="Revenue, Costs, Profit",
                   var_name="what", value_name="amount")
        chart(f"{shop} by month", long, "line", x="month", y="amount",
              color="what", markers=True, hovermode="x unified",
              y_format=",.0f", color_map_json=json.dumps(
                  {"Revenue": colour, "Costs": "#8491b3",
                   "Profit": "#58dba0" if shop != "University" else "#b79bff"
                   }))
        chart(f"{shop} menu", keep(menu, shop), "bar", x="item", y="revenue",
              color="group", category_order="total descending",
              barmode="stack", y_format=",.0f")
        heat(f"{shop} hours", keep(hours, shop))
        table(f"{shop} best days", keep(sorted_days, shop),
              "date.day_name.label label Date", "date.day_name label Day",
              "revenue label Revenue", "revenue format £,.0f",
              "revenue bar #4cc3ff", "revenue width 260", "orders label Orders",
              "hide shop, date",
              width=560, height=300)

    # ---- products
    items = group("By product", sales, "group, item",
                  "revenue = sum of revenue", "orders = sum of orders")
    chart("The menu", items, "treemap", path="group, item", values="revenue",
          color="group", margin="10,10,10,10")
    chart("Thirteen products", add(
        "transform.sort", "Most first", 3, items, by="revenue",
        descending=True), "bar",
        x="revenue", y="item", color="group", orientation="horizontal",
        barmode="stack", x_format="£,.0f",
        margin="110,20,40,30")
    chart("What each shop sells", group(
        "Shops by group", sales, "shop, group", "revenue = sum of revenue"),
        "bar", x="shop", y="revenue", color="group", y_format=",.0f")
    item_months = add("transform.date_part", "Product month", 3, group(
        "Products by month", dated, "month, group, item",
        "revenue = sum of revenue", "orders = sum of orders"),
        column="month", part="month", output_column="no")
    item_wide = add("transform.pivot", "Products, a column a month", 3,
                    item_months, index="item", columns="no", values="orders",
                    headers="values only", order="sorted")
    ranked = add("transform.expression", "Price", 3, add(
        "transform.join", "Products with months", 3, items, item_wide,
        on="item"), expressions="price = revenue / orders")
    table("Products", ranked, "item label Product", "group label Group",
          *(f"group = {name} => fg {colour}, bold"
            for name, colour in KINDS.items()),
          "orders label Orders", "orders format ,.0f", "orders bar #58dba0",
          "orders width 150", "revenue label Revenue", "revenue format £,.0f",
          "revenue bar #4cc3ff", "revenue width 150", "price label Price",
          "price format £.2f", "trend label \"Orders, January to December\"",
          "trend spark area #22d3ee smooth high #58dba0 low #ff7d9c 150px "
          "from 1..12 hide", "trend width 190",
          width=900, height=460, sort="revenue", sort_dir="descending")
    swing = add("transform.filter_rows", "Four that swing", 3, item_months,
                column="item", match="is one of",
                value="Iced latte, Salad, Soup, Toastie")
    chart("Warm and cold", swing, "line", x="month", y="orders", color="item",
          line_shape="spline", title="Four that follow the weather")
    chart("Price and popularity", ranked, "scatter", x="price", y="orders",
          color="group", size="revenue", text="item", size_max=46,
          title="Price against orders", x_format="£.2f")

    # ---- money
    kinds = group("Costs by kind", costs, "month, cost",
                  "amount = sum of amount")
    chart("Costs by month", kinds, "area", x="month", y="amount",
          color="cost", color_map_json=json.dumps(SPENT), y_format=",.0f")
    chart("Costs by shop", costs, "sunburst", path="shop, cost",
          values="amount", color="shop", margin="10,10,10,10")
    chart("Taken, spent and left", add(
        "transform.unpivot", "In rows", 3, whole, id_columns="shop",
        value_columns="Revenue, Costs, Profit", var_name="what",
        value_name="amount"), "bar", x="shop", y="amount", color="what",
        y_format=",.0f", color_map_json=json.dumps(
            {"Revenue": "#4cc3ff", "Costs": "#8491b3", "Profit": "#58dba0"}))
    chart("Profit by month", both, "bar", x="month", y="profit", color="shop",
          barmode="relative", y_format=",.0f")
    table("Profit", whole, "shop label Shop", "revenue label Revenue",
          "costs label Costs", "profit label Profit",
          "revenue, costs, profit format £,.0f", "profit bar #58dba0",
          "profit width 170", "margin label Margin", "margin format .1%",
          "revenue, costs, profit total sum",
          "show shop, revenue, costs, profit, margin",
          width=620, height=220)

    # ---- customers
    chart("Ratings by month", stars, "line", x="month", y="rating",
          color="shop", markers=True, y_format=".1f")
    chart("Average rating", shop_stars, "bar", x="shop", y="rating",
          color="shop", barmode="stack", min_y=3, max_y=5, y_format=".1f", legend="hide",
          title="Average rating, out of five")
    chart("What they write about", add(
        "transform.sort", "Most written about first", 3, group(
            "By subject", told, "about", "comments = count of comment"),
        by="comments", descending=True), "bar",
        x="comments", y="about", orientation="horizontal",
        margin="80,20,40,30",
        color_sequence="Safe", title="What the comments are about")
    table("Comments", add("transform.date_part", "Name the month of it", 1, told,
                          column="month", part="month name",
                          output_column="name"),
          "show name, shop, stars, about, comment", "name label Month",
          "shop label Shop", "stars label Stars",
          "stars >= 4 => fg #58dba0, bold", "stars <= 2 => fg #ff7d9c, bold",
          "about label About",
          "comment label \"In their words\"", "comment width 420",
          "wrap", width=900, height=420)

    # ---- everything
    full = group("Everything", add(
        "transform.date_part", "Its month by name", 1, dated, column="month",
        part="month name", output_column="name"), "shop, month, name, group",
                 "orders = sum of orders", "revenue = sum of revenue")
    table("Every month", full, "shop label Shop", "name label Month",
          "hide month", "group label Group", "orders label Orders",
          "revenue label Revenue", "orders format ,.0f",
          "revenue format £,.0f", "orders, revenue total sum",
          mode="grouped", group_by="shop, name", groups_start="folded",
          width=700, height=500)

    shops = "\n".join(SHOP_PAGE.format(shop=shop, words=words)
                      for shop, words in SHOP_WORDS.items())
    graph.add_page(Page(
        id="report", title="Coffee shops in detail", kind="report",
        body=REPORT.replace("%SHOPS%", shops), custom_css=LIVE_THEMES[THEME] + STYLE,
        preview_mode="web", web=WebSettings(
            sidebar="open", topbar=True, menus=True, split=True,
            paged="headings", pager=True, icon="☕")))
    add("io.save_report", "Save the page", 5, page="report", format="HTML",
        path=str(folder / "out.html"))
    return graph


def simple(registry, folder: Path):
    graph, *_ = readme_shots.build(registry, folder)
    graph.pages["report"].title = "Coffee shops in 2026"
    save = graph.add_node(registry.instantiate("flograph.io.save_report"))
    for name, value in (("page", "report"), ("format", "HTML"),
                        ("path", str(folder / "out.html"))):
        graph.set_param(save.id, name, value)
    return graph


def main() -> int:
    os.environ.update(FLOGRAPH_SCHEDULER="off", FLOGRAPH_ASK="off",
                      FLOGRAPH_KEYS="file")
    sys.path.insert(0, str(ROOT / "src"))
    with tempfile.TemporaryDirectory(prefix="flograph-site-",
                                     ignore_cleanup_errors=True) as tmp:
        os.environ["FLOGRAPH_USER_DIR"] = str(Path(tmp) / "user")
        from flograph.core import NodeRegistry, serialization
        from flograph.engine import headless

        registry = NodeRegistry()
        registry.load_builtins()
        failed = 0
        for name, make in (("sample-report", simple), ("sample-detail", build)):
            folder = Path(tmp) / name
            folder.mkdir()
            flow = folder / f"{name}.flograph"
            serialization.save(make(registry, folder), flow)
            failed |= headless.main([str(flow)]) or 0
            made, out = folder / "out.html", SITE / f"{name}.html"
            if made.is_file():
                out.write_bytes(made.read_bytes())
                print("saved", out, f"{out.stat().st_size / 1e6:.1f} MB")
        sys.stdout.flush()
        os._exit(failed)        # a web page still open may hold Python up


if __name__ == "__main__":
    raise SystemExit(main())
