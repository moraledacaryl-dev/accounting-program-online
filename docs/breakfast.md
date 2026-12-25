# Breakfast

## Included Breakfast
- Guest Breakfast
  - Claimed
  - Unclaimed
- Overuse
  - Extra Portion
  - Additional Serving

## Paid Breakfast
- Guest Paid
  - Additional Breakfast
  - Walk-in
- Non-Guest
  - External Customers
  - Staff Guests

## Breakfast Allocation
- Package Allocation
  - Included in Room
  - Promo Package
- Separate Billing
  - Paid Upgrade
  - Add-on Breakfast

## Inventory Usage
- Staples
  - Eggs
  - Rice
  - Bread
- Proteins
  - Meat
  - Sausages
- Drinks
  - Coffee
  - Juice

## Cost
- Food Cost
  - Ingredient Cost
  - Portion Cost
- Allocation
  - Labor
  - Kitchen Overhead

## Waste
- Spoilage
  - Expired Ingredients
- Overproduction
  - Leftovers
  - Unserved Meals

## Night-before plan (review candidate, default disabled)

Reception may confirm tomorrow's eligible allowance, then save a meal, exactly one included brewed coffee or sikwate, and an optional note for each guest. Additional guests are explicitly chosen. The booking must already be eligible and allowance explicitly confirmed; check-in day remains excluded, checkout morning included. A saved plan is not a charge, fulfilled meal, order or redeemed slot. It can be revised/cancelled before actual reservation. No-shows expire without charges or redemption. Changes use per-slot revision checks; original request IDs retain their existing semantics. Upon actual POS reservation, the current plan revision is checked and linked in the same transaction; original plans and actual snapshots are preserved. No financial, folio, stock or legacy breakfast-log rows are written by planning.

Activation requires protected backend-only `ACCOUNTING_BREAKFAST_PRESELECTION_ENABLED=true` and a verified loopback `ACCOUNTING_BREAKFAST_POS_CATALOG_URL` against the paired POS service. Existing dedicated credential is reused, no unrelated permissions or configuration. The scoped POS planning catalog returns only active eligible meals (IDs and names) plus two stable included drink choices, not retail or cost prices. No automatic stock or journal changes. Keep disabled until the paired service and actual beverage station are verified.
