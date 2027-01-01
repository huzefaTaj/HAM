from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import User
from dashboard.annual import annual_data
from payments.models import Payment
from savings.models import SavingsAccount


class AnnualReportTests(TestCase):
    def setUp(self):
        self.year = timezone.now().year - 1
        self.user = User.objects.create(email='test@example.com', must_change_password=False)
        self.client.cookies[settings.JWT_ACCESS_COOKIE] = str(AccessToken.for_user(self.user))

    def test_all_roles_can_download(self):
        for role in User.Role.values:
            with self.subTest(role=role):
                self.user.role = role
                self.user.save()
                dashboard = self.client.get(reverse('hello_dashboard'))
                self.assertContains(dashboard, f'Download {self.year} annual report')
                response = self.client.get(reverse('annual_report'))
                self.assertEqual(response['Content-Type'], 'application/pdf')
                self.assertIn(f'{self.year}.pdf', response['Content-Disposition'])
                self.assertTrue(response.content.startswith(b'%PDF'))

    def test_download_requires_login(self):
        self.client.cookies.clear()
        url = reverse('annual_report')
        self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}",
                             fetch_redirect_response=False)

    def test_year_end_snapshot(self):
        account = SavingsAccount.objects.create(user=self.user)
        date = timezone.now().replace(year=self.year, month=12, day=31)
        SavingsAccount.objects.filter(pk=account.pk).update(created_at=date)
        for amount, active in [(2000, True), (4000, False)]:
            payment = Payment.objects.create(savings_account=account, amount=amount, active=active)
            Payment.objects.filter(pk=payment.pk).update(created_at=date)
        for day in (1, 2):
            payment = Payment.objects.create(savings_account=account, amount=1000,
                                             applies_to_year=self.year + 1)
            Payment.objects.filter(pk=payment.pk).update(
                created_at=date.replace(year=self.year + 1, month=1, day=day, hour=23)
            )
        report = annual_data(self.year)
        self.assertEqual(report['closing'], 3000)
        self.assertIsNone(report['growth'])
        self.assertEqual(report['overdue'][0]['due'], 3000)
        self.assertEqual(report['months'][-1]['deposits'], 1000)
