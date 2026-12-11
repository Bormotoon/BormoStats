---
title: Pricing, Advertising, and Reviews
description: Inspect buyer-facing prices, configure ad bidding rules, and reply to customer reviews.
---

## Pricing and repricer

In **Pricing**, locate your product and compare the seller price against the buyer price. The buyer price may be lower due to marketplace-funded discounts. This screen also displays unit costs and the break-even point—the threshold below which a sale loses money given your recorded expenses.

![Pricing table showing seller price, buyer price, cost of goods, and margin.](../../../../../screenshots/en/pricing.png)

The repricer calculates how to adjust your seller price to reach a target buyer price. Start with a single product in simulation mode. Review the proposed price, step limit, and execution log. In simulation mode, BormoStats records the calculation without pushing price changes to the marketplace.

## Advertising analytics

On the **Advertising** screen, select a marketplace, date range, and campaign. Compare ad spend, orders, and campaign revenue. The ad spend ratio (ACOS / DRR) shows what share of revenue went toward advertising. If a campaign's ratio spikes, inspect daily spend and order trends.

![Advertising analytics with campaign filters and spend-versus-orders trends.](../../../../../screenshots/en/ads.png)

In **Bidder**, configure automated bid adjustment rules. Set a maximum bid cap and test proposals in simulation mode first. Before prices or bids can be pushed live to a marketplace, an administrator must explicitly enable live write actions on the server. See [marketplace actions documentation](https://github.com/Bormotoon/BormoStats/blob/main/docs/marketplace_actions.md) for details.

![Bidder screen showing ad bid management rules and simulation mode.](../../../../../screenshots/en/bidder.png)

## Replying to customers

Open **Reviews** and filter by marketplace or work from the unified feed. Open a review, write your reply, or pick a template. If AI drafts are enabled, review and edit the suggested response before sending. Automated replies are configured separately under the **Auto-replies** tab.

![Demo store reviews showing customer feedback and reply options.](../../../../../screenshots/en/reviews.png)
