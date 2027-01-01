from collections import defaultdict
from decimal import Decimal

from django.db.models import Sum
from django.db.models.functions import Coalesce, ExtractMonth, ExtractYear
from django.utils import timezone

from core.constants import ANNUAL_DUE, FINE_ALLOWED, MONTHLY_DUE, MONTHLY_FINE
from ledger.models import Fine
from payments.models import Payment


def contribution_history(year, user_id=None, *, through_date=None):
    payments = Payment.objects.filter(payment_type=Payment.Type.CONTRIBUTION, active=True)
    if through_date is not None:
        payments = payments.filter(created_at__date__lte=through_date)
    if user_id is not None:
        payments = payments.filter(savings_account__user_id=user_id)
    rows = (
        payments.annotate(effective_year=Coalesce('applies_to_year', ExtractYear('created_at')))
        .filter(effective_year__lte=year)
        .annotate(month=ExtractMonth('created_at'))
        .values('savings_account__user_id', 'effective_year', 'month')
        .annotate(total=Sum('amount'))
        .order_by('effective_year', 'month')
    )
    history = defaultdict(list)
    for row in rows:
        history[row['savings_account__user_id']].append(row)
    return history


def contribution_balance(history, start_year, year):
    """Return current-year credits by month and total unpaid contributions."""
    arrears = ANNUAL_DUE * (year - start_year)
    monthly = {}
    for row in history:
        # Imported records before account opening belong to the previous ledger.
        if row['effective_year'] < start_year:
            continue
        amount = row['total']
        applied = min(arrears, amount)
        arrears -= applied
        if row['effective_year'] == year:
            monthly[row['month']] = amount - applied
    return monthly, arrears + max(Decimal('0'), ANNUAL_DUE - sum(monthly.values()))


def member_balance(account, year):
    history = contribution_history(year, account.user_id)
    return contribution_balance(history[account.user_id], account.created_at.year, year)


def missed_months(month_totals, elapsed_months):
    """Walk each completed month in order: a month is only "covered" if the
    cumulative contribution paid by that point already met its cumulative
    due. A later lump-sum payment can't retroactively fix an earlier month
    that already missed its checkpoint."""
    missed = 0
    cumulative_paid = Decimal('0')
    for month in range(1, elapsed_months + 1):
        cumulative_paid += month_totals.get(month, Decimal('0'))
        if cumulative_paid < month * MONTHLY_DUE:
            missed += 1
    return missed


def compute_fine_due(account, year=None):
    """Fine still owed for one account: gross fine from missed months, minus
    any fine payments already made this year."""
    if not FINE_ALLOWED:
        return Decimal('0')
    if account is None:
        return Decimal('0')

    year = year or timezone.now().year
    elapsed_months = timezone.now().month - 1

    month_totals, _ = member_balance(account, year)

    gross_fine = missed_months(month_totals, elapsed_months) * MONTHLY_FINE

    fine_paid = (
        Payment.objects.filter(savings_account=account, payment_type=Payment.Type.FINE, active=True)
        .annotate(effective_year=Coalesce('applies_to_year', ExtractYear('created_at')))
        .filter(effective_year=year)
        .aggregate(total=Sum('amount'))['total']
        or Decimal('0')
    )

    fine_due = gross_fine - fine_paid
    return fine_due if fine_due > 0 else Decimal('0')


def sync_fine(account, fine_due):
    if account is None:
        return
    if not FINE_ALLOWED:
        fine_due = Decimal('0')
    Fine.objects.update_or_create(savings_account=account, defaults={'fine_due': fine_due})
