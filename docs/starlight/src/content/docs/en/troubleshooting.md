---
title: Troubleshooting
description: Check application startup, report access, and data collection task status.
---

## Page does not open

Open a terminal in the BormoStats directory and run:

```bash
make ps
```

This command shows which application services are running. If Docker is not running yet, start Docker Desktop or ask your administrator to start Docker on the server, then run `make up` again. For a local installation, verify that you are opening `https://localhost:18443/ui/`. For a server installation, confirm the address with your administrator.

If services fail to start, run `make logs`. Copy the error message and redact any API keys, passwords, or store data before sharing it. Press `Ctrl+C` to exit log viewing.

## No data after connecting

1. Check the date range, selected marketplace, and account. Pick dates when you know sales occurred.
2. Open **System** and check service health and last update timestamps. If a sync task is still running, wait for it to finish.
3. If collection returned an authorization error, open **Settings**, verify your API key permissions in the seller portal, and save the connection again.
4. If recent data appears but older history is missing, run a [historical backfill](../connect-marketplaces/#find-your-first-data).

![System screen showing service statuses and last update timestamps.](../../../../../screenshots/en/system.png)

## Unable to sign in

Click **Forgot password?** on the sign-in screen. Enter the owner email, the `ADMIN_API_KEY` setup key, and a new password. The setup key is stored in the `.env` file on the computer or server running BormoStats.

If the error persists, include the error text and reproduction steps in a [GitHub issue](https://github.com/Bormotoon/BormoStats/issues/new/choose). For administrators, see [service monitoring and diagnostics](../technical/operations/).
