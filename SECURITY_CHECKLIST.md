# Security checklist before publishing

- The supplied archive contains a `.env` file with an admin email/password and Razorpay test credentials. This file has been excluded from this GitHub-ready copy.
- Treat any credentials that have ever been shared in an archive as exposed. Change the platform admin password and rotate/revoke the Razorpay key secret in the Razorpay Dashboard before using those credentials again.
- If the same admin password was used anywhere else, change it there too.
- Keep your real `.env` only on your computer/server. Commit `.env.example`, which contains placeholders only.
- Do not upload customer information, production databases, private backups, or real payment credentials.
- If secrets were already pushed to a public GitHub repository, deleting the file in a later commit is not enough: rotate the credentials immediately and clean repository history if needed.
