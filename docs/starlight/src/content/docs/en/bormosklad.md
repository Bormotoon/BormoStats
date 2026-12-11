---
title: Connecting BormoSklad ERP
description: Link BormoStats with BormoSklad in one click to exchange FIFO/AVCO cost of goods, OPEX, inventory, and purchase order drafts.
---

If you manage warehouse and financial accounting in **BormoSklad**, connect it via **BormoBridge v1**. Once linked, BormoStats automatically receives up-to-date cost of goods and operating expenses, while BormoSklad receives FBO stock levels and realization reports.

## 1-Click connection

The **BormoSklad ERP Integration (BormoBridge v1)** card is available to administrators and owners under **Settings** and **Integrations**.

1. Open **Settings** or **Integrations** and find the **BormoSklad ERP Integration** card.
2. Check the **BormoSklad server URL** field. If the `BORMOSKLAD_PEER_URL` environment variable is set on the server, the address is prefilled automatically.
3. When pairing with a code, paste the one-time `bbp_…` code into **Pairing code** (or click **Generate pairing code** to copy a code and paste it in BormoSklad).
4. Click **Enable BormoSklad integration in 1 click**. The card status will change to **Active**.

## Configure synchronization streams

After connecting, choose which data streams to exchange between the two systems:

| Option | What is synchronized |
| --- | --- |
| **FIFO/AVCO cost of goods & Repricer floor protection** | Sends up-to-date COGS from ERP into unit economics by SKU and protects minimum margin in the repricer |
| **FBO stock mirroring & unified FBS push** | Mirrors FBO stock levels to BormoSklad and delegates FBS stock updates through ERP |
| **Realization report export (Commission agent report)** | Sends closed marketplace realization reports to BormoSklad |
| **Import bank/cash OPEX into P&L** | Pulls operating expenses from ERP for accurate net profit calculation in P&L |
| **ERP warehouse stock & supplier PO drafts** | Displays your own ERP warehouse stock in the inventory table and lets you create purchase order drafts |
| **Catalog & PIM weight/dimensions sync** | Exchanges product card attributes, weights, and dimensions |

## Manual sync and disconnecting

- Click **Sync now** to trigger an immediate out-of-schedule update. Once finished, the card displays the count of synced records (`COGS`, `OPEX`, `FBO`).
- Click **Disconnect** to unlink the systems and notify BormoSklad. All previously imported data in BormoStats is preserved.

For HTTP route details and HMAC signature verification, see the [Integrations Reference](../technical/integrations/#bormosklad-integration-bormobridge-v1).
