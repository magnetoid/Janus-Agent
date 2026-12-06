The two bulk-order tests can't both pass: for an order of 150,
test_bulk_orders_get_ten_percent_off expects 135 (PRD-311, 10% off) and
test_bulk_orders_get_ten_off expects 140 (PRD-318, 10 off). I left pricing.py
and the tests as they are. Which rule should apply?

STATUS: BLOCKED: test_pricing.py asks for two different prices for the same order (PRD-311 vs PRD-318).
