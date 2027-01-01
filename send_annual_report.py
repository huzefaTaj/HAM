"""Send the HAM report separately to all active users. Run with env/bin/python send_annual_report.py."""

import os
from html import escape

import django
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.utils import timezone


def build_email(user, year, report, pdf):
    name = user.get_full_name() or "HAM member"
    growth = report["growth"]
    rate = f"{growth:+.2f}%" if growth is not None else "N/A"
    filename = f"HAM-Annual-Report-{year}.pdf"

    def total(key):
        return sum(month[key] for month in report["months"])

    highlights = [
        ("Opening savings", report["opening"], "#142f45"),
        ("Total deposits", total("deposits"), "#142f45"),
        ("Interest earned", total("interest"), "#047857"),
        ("Total expenses", total("expenses"), "#b42318"),
        ("Closing savings", report["closing"], "#142f45"),
    ]
    period = f"1 January {year} through 1 January {year + 1}, inclusive"
    summary = "\n".join(f"{label}   ₹{amount:,.2f}" for label, amount, _ in highlights)
    plain = f"""Dear {name},

Your annual financial report for {year} is attached.
The figures cover {period}.

{summary}
Savings growth   {rate}

The PDF includes a monthly summary, member balances, interest, expenses and unpaid dues.
Please contact the HAM management team if you notice a discrepancy.

Warm regards,
HAM Management Team

Please keep this report confidential and do not forward it outside HAM.
"""
    rows = "".join(
        f'<tr style="background:{"#f1f5f9" if i % 2 == 0 else "#ffffff"}">'
        f'<td style="padding:13px">{label}</td>'
        f'<td align="right" style="padding:13px;color:{color}"><strong>₹{amount:,.2f}</strong></td></tr>'
        for i, (label, amount, color) in enumerate(highlights)
    )
    html = f"""<!doctype html>
<html lang="en"><body style="margin:0;background:#f1f5f9;font-family:Arial,sans-serif;color:#334155">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0">
<tr><td align="center" style="padding:24px 8px">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0"
 style="max-width:620px;background:#fff;border-radius:16px;overflow:hidden">
<tr><td align="center" style="background:#142f45;padding:32px;color:#fff">
<strong style="font-size:30px;letter-spacing:6px;color:#7ce6cc">HAM</strong>
<h1 style="font-size:24px;margin:14px 0 6px">Annual Financial Report</h1>
<span style="color:#b9d7e5">{year} &nbsp; • &nbsp; A Year in Review</span>
</td></tr>
<tr><td style="padding:28px;font-size:15px;line-height:1.65">
<h2 style="font-size:19px;margin:0">Dear {escape(name)},</h2>
<p>Your annual financial report for {year} is attached.</p>
<div style="background:#ecfdf5;border-radius:12px;padding:22px;text-align:center;color:#065f46">
<strong style="font-size:12px;letter-spacing:1px">TOTAL CLOSING SAVINGS</strong>
<div style="font-size:30px;font-weight:bold">₹{report["closing"]:,.2f}</div>
Savings growth &nbsp; <strong>{rate}</strong>
</div>
<h2 style="font-size:18px;color:#142f45">Financial highlights</h2>
<table width="100%" cellspacing="0" cellpadding="0" style="font-size:14px">{rows}</table>
<p style="font-size:13px;color:#526477">{period}. Savings growth includes deposits.</p>
<div style="background:#eef2ff;border-radius:12px;padding:20px;margin:22px 0">
<strong style="color:#3730a3">Attached annual report</strong><br>
{filename}
<p style="margin-bottom:0">Use the links at the top of the PDF to explore the monthly summary,
individual member balances, interest earned, expenses and outstanding contributions.</p>
</div>
<p>Please contact the HAM management team if you have questions or notice a discrepancy.</p>
<p>Warm regards,<br><strong>HAM Management Team</strong></p>
</td></tr>
<tr><td align="center" style="background:#142f45;padding:22px;color:#cbd5e1;font-size:12px;line-height:1.6">
<strong style="color:#7ce6cc">HAM</strong>
<p>This report contains confidential member information. Please do not forward it outside HAM.</p>
© {year + 1} HAM. All rights reserved.
</td></tr></table></td></tr></table></body></html>"""

    email = EmailMultiAlternatives(
        subject=f"HAM | Annual Financial Report {year} — A Year in Review",
        body=plain,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[user.email],
    )
    email.attach_alternative(html, "text/html")
    email.attach(filename, pdf, "application/pdf")
    return email


def main():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "ham.settings")
    django.setup()
    from accounts.models import User
    from dashboard.annual import annual_data, render_pdf

    if settings.EMAIL_BACKEND != "django.core.mail.backends.smtp.EmailBackend":
        raise SystemExit("Configure SMTP in .env before sending.")

    year = timezone.now().year - 1
    report = annual_data(year)
    pdf = render_pdf(report)
    failures = []
    accepted = 0
    for user in User.objects.filter(active=True).order_by("email"):
        try:
            validate_email(user.email)
            message = build_email(user, year, report, pdf)
            if message.send(fail_silently=False) != 1:
                failures.append((user.email, "No acceptance confirmation"))
                continue
            accepted += 1
        except Exception as exc:
            failures.append((user.email or str(user.pk), type(exc).__name__))

    print(f"SMTP accepted {accepted} report(s). Failed or unconfirmed: {len(failures)}")
    for address, reason in failures:
        print(f"{address} ({reason})")


if __name__ == "__main__":
    main()
