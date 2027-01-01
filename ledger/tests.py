from unittest.mock import patch

from django.conf import settings
from django.test import RequestFactory, TestCase
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import User
from ledger.views import hello_ledger
from payments.models import Payment
from payments.views import send_payment
from savings.models import SavingsAccount


class RolloverTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(email='member@example.com', role=User.Role.ACCOUNTANT)
        self.account = SavingsAccount.objects.create(user=self.user)
        self.year = timezone.now().year
        self.open_years_ago(1)

    def open_years_ago(self, years):
        opened = timezone.now().replace(year=self.year - years, month=1, day=1)
        SavingsAccount.objects.filter(pk=self.account.pk).update(created_at=opened)

    def assert_balance(self, paid, remaining):
        with patch('ledger.views.render') as render:
            hello_ledger(RequestFactory().get('/'))
        row, = render.call_args.args[2]['rows']
        self.assertEqual((row['paid'], row['remaining'], row['fully_paid']),
                         (paid, remaining, remaining == 0))

    def test_oldest_first(self):
        self.assert_balance(0, 12000)
        for paid, remaining in [(0, 9000), (0, 6000), (3000, 3000), (6000, 0)]:
            Payment.objects.create(savings_account=self.account, amount=3000)
            self.assert_balance(paid, remaining)

    def test_multiple_years_and_pending(self):
        self.open_years_ago(2)
        Payment.objects.create(savings_account=self.account, amount=4000, applies_to_year=self.year-2)
        Payment.objects.create(savings_account=self.account, amount=6000, active=False)
        self.assert_balance(0, 14000)
        Payment.objects.create(savings_account=self.account, amount=9000, applies_to_year=self.year)
        self.assert_balance(1000, 5000)

    def test_prior_year_settled_and_imports_excluded(self):
        for offset in (2, 1):
            Payment.objects.create(savings_account=self.account, amount=6000,
                                   applies_to_year=self.year-offset)
        self.assert_balance(0, 6000)

    @patch('payments.views.render')
    def test_combined_payment_limit(self, render):
        for amount in (12001, 12000):
            request = RequestFactory().post('/', {'payment_type': 'contribution', 'amount': amount})
            request.user = self.user
            send_payment(request)
            context = render.call_args.args[2]
            self.assertEqual(bool(context['error']), amount > 12000)
        self.assertEqual(context['remaining_allowed'], 0)
        self.assertEqual(context['paid_this_year'], 6000)
        self.assert_balance(6000, 0)

    def test_balance_sheet_renders_contributions(self):
        self.user.must_change_password = False
        self.user.save(update_fields=['must_change_password'])
        self.client.cookies[settings.JWT_ACCESS_COOKIE] = str(AccessToken.for_user(self.user))
        Payment.objects.create(savings_account=self.account, amount=6000)
        response = self.client.get('/ledger/balance-sheet/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['totals']['contribution'], 6000)
