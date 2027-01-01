from calendar import month_abbr
from collections import Counter
from datetime import date
from decimal import Decimal
from io import BytesIO

from django.db.models import Sum
from django.db.models.functions import TruncMonth
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import landscape, A4
from reportlab.pdfgen.canvas import Canvas

from accounts.models import User
from core.constants import ANNUAL_DUE
from expenses.models import Expense
from income.models import Income
from ledger.services import contribution_balance, contribution_history
from payments.models import Payment


def annual_data(year):
    cutoff = date(year + 1, 1, 1)
    history = contribution_history(cutoff.year, through_date=cutoff)
    members = {}
    users = User.objects.exclude(role=User.Role.SUPER_ADMIN).prefetch_related(
        'savings_accounts'
    ).order_by('first_name', 'last_name', 'id')
    for user in users:
        accounts = list(user.savings_accounts.all())
        first = min(accounts, key=lambda a: a.created_at, default=None)
        start = (first or user).created_at.year
        if start > year:
            continue
        # January 1 receipts settle prior dues without charging the new annual due.
        _, total_due = contribution_balance(history[user.pk], start, cutoff.year)
        due = max(Decimal('0'), total_due - ANNUAL_DUE)
        unpaid = min(due, ANNUAL_DUE)
        members[user.pk] = Counter(
            name=user.get_full_name() or (first.account_id if first else user.email),
            credited=ANNUAL_DUE - unpaid, due=due,
            unpaid=unpaid, older=due - unpaid,
        )

    # Reconstruct balances from posted transactions, independently of dues allocation.
    payments = Payment.objects.filter(active=True, created_at__date__lte=cutoff).exclude(
        payment_type=Payment.Type.FINE
    ).values('savings_account__user_id', 'created_at', 'entry_type', 'payment_type', 'amount')
    months = [Counter() for _ in range(13)]
    for p in payments.iterator():
        row = members.get(p['savings_account__user_id'])
        if row is None:
            continue
        amount = p['amount'] if p['entry_type'] == Payment.EntryType.CREDIT else -p['amount']
        row['closing'] += amount
        if p['created_at'].year < year:
            row['opening'] += amount
        elif p['payment_type'] == Payment.Type.CONTRIBUTION:
            row['deposits'] += amount
            months[12 if p['created_at'].year > year else p['created_at'].month - 1]['deposits'] += amount
        elif p['payment_type'] == Payment.Type.EXPENSE:
            row['expenses'] -= amount
        elif p['payment_type'] == Payment.Type.INTEREST:
            row['interest'] += amount
        else:
            row['other'] += amount

    # Use the same organization-wide income and expense records as the dashboard.
    for key, source in (
        ('interest', Income.objects.filter(income_type=Income.Type.INTEREST)),
        ('expenses', Expense.objects.all()),
    ):
        for item in source.filter(active=True, created_at__date__range=(date(year, 1, 1), cutoff)).values(
            month=TruncMonth('created_at')
        ).annotate(total=Sum('amount')):
            months[12 if item['month'].year > year else item['month'].month - 1][key] = item['total']
    rows = list(members.values())
    opening = sum(r['opening'] for r in rows)
    closing = sum(r['closing'] for r in rows)
    growth = Decimal(100) * (closing - opening) / opening if opening > 0 else None
    return dict(year=year, members=rows, months=months, opening=opening, closing=closing,
                growth=growth, overdue=sorted((r for r in rows if r['due'] > 0),
                                             key=lambda r: -r['due']))


def render_pdf(data):
    buffer = BytesIO()
    pdf = Canvas(buffer, pagesize=landscape(A4))
    year = data['year']
    pdf.setTitle(f'HAM | Annual report {year}')
    navy, teal, muted, red = '#142F45', '#007566', '#486478', '#AF3828'
    sections = ['Overview', 'Member balances', 'Unpaid dues']

    def box(x, y, w, h, color):
        pdf.setFillColor(HexColor(color))
        pdf.rect(x, y, w, h, stroke=0, fill=1)

    def label(x, y, value, size=10, color=navy, bold=False, right=False, width=200):
        font = 'Helvetica-Bold' if bold else 'Helvetica'
        text = str(value)
        size = min(size, size * width / max(1, pdf.stringWidth(text, font, size)))
        pdf.setFillColor(HexColor(color))
        pdf.setFont(font, size)
        (pdf.drawRightString if right else pdf.drawString)(x, y, text)

    def page(section, title, subtitle, cards, first):
        if first:
            pdf.bookmarkPage(section)
            pdf.addOutlineEntry(section, section)
        box(0, 548, 842, 48, navy)
        label(34, 567, f'HAM    /    FINANCE     {year}', 12, '#FFFFFF', True)
        for i, name in enumerate(sections):
            x = 450 + i * 124
            label(x, 567, name, 11, '#7CE6CC' if name == section else '#FFFFFF', True)
            pdf.linkRect('', name, (x-4, 554, x+110, 589), thickness=0)
        label(34, 508, title, 26, bold=True, width=600)
        label(808, 510, f'01 JAN {year}   -   01 JAN {year + 1}    /    INR', 10, muted, True, True)
        label(34, 486, subtitle, 11, muted, width=770)
        for i, (key, value) in enumerate(cards):
            x = 34 + i * 196
            box(x, 409, 186, 58, '#EAF5F3')
            label(x+12, 447, key.upper(), 9, muted, True)
            display = value if isinstance(value, str) else f'{value:,.2f}'
            label(x+12, 421, display, 18, red if display.startswith('-') else teal, True, width=162)
        box(34, 43, 774, 1, '#CADBE2')
        label(34, 24, 'HAM    /    Confidential member report', 9, muted)
        label(808, 24, f'{year}      /      {pdf.getPageNumber():02}', 9, muted, True, True)

    def table(rows, headings, keys, note, total_label='Page total'):
        box(34, 367, 774, 24, navy)
        step = 613 / len(keys)
        for i, heading in enumerate(headings):
            label(45 if not i else 797-step*(len(keys)-i), 375, heading,
                  10, '#FFFFFF', True, bool(i), step-6)
        if not rows:
            label(45, 340, 'No outstanding contributions at the cutoff.', 12, teal, width=500)
        totals = {key: sum(row[key] for row in rows) for key in keys}
        for i, row in enumerate(rows + [dict(totals, name=total_label)]):
            y = 346-i*21
            total = i == len(rows)
            box(34, y, 774, 21, '#DBEFEA' if total else ('#F1F5F8' if i % 2 else '#FFFFFF'))
            label(45, y+7, row['name'], 10, navy, total, width=130)
            for j, key in enumerate(keys):
                value = row[key]
                label(797-step*(len(keys)-1-j), y+7, f'{value:,.2f}', 10,
                      red if value < 0 else navy, total, True, step-6)
        label(34, 55, note, 9, muted, width=774)
        pdf.showPage()

    months = data['months']
    for i, row in enumerate(months, 1):
        row['name'] = month_abbr[i] if i <= 12 else f'01 Jan {year + 1}'
    growth = data['growth']
    page(sections[0], 'Annual financial summary',
         'Savings growth includes deposits. The final row before the total covers January 1 of the following year.',
         [('Opening savings', data['opening']), ('Closing savings', data['closing']),
          ('Savings growth', 'N/A' if growth is None else f'{growth:+.2f}%'),
          ('Total deposits', sum(m['deposits'] for m in months))], True)
    table(months, ['Month', 'Deposits', 'Interest', 'Expenses'],
          ['deposits', 'interest', 'expenses'],
          'Growth = change in savings divided by opening savings. N/A indicates no positive opening balance. Select a section above to navigate.', 'Annual total')

    members = data['members']
    for start in range(0, len(members) or 1, 13):
        page(sections[1], 'Member balance sheet',
             'Opening savings + deposits + interest + other net activity - expenses = closing savings.',
             [('Members', str(len(members))), ('Interest earned', sum(r['interest'] for r in members)),
              ('Expenses', sum(r['expenses'] for r in members)), ('Closing savings', data['closing'])], not start)
        table(members[start:start+13],
              ['Member', 'Opening', 'Deposits', 'Interest', 'Other net', 'Expenses', 'Closing'],
              ['opening', 'deposits', 'interest', 'other', 'expenses', 'closing'],
              'Balances use approved ledger entries by posting date. Other net includes distributed income and any remaining savings credits or debits.')

    overdue = data['overdue']
    for start in range(0, len(overdue) or 1, 13):
        page(sections[2], 'Unpaid contributions',
             f'Members with unpaid dues after payments through 1 January {year + 1}. New annual dues are excluded.',
             [('Members overdue', str(len(overdue))), ('Annual due per member', ANNUAL_DUE),
              ('Older dues left', sum(r['older'] for r in overdue)),
              ('Total outstanding', sum(r['due'] for r in overdue))], not start)
        table(overdue[start:start+13], ['Member', 'Older dues left', f'{year} credited', f'{year} unpaid', 'Total due'],
              ['older', 'credited', 'unpaid', 'due'],
              'Contributions settle older dues first. Credited shows only the portion applied to this year. Outstanding contributions exclude fines.')
    pdf.save()
    return buffer.getvalue()
