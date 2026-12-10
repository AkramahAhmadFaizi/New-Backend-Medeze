-- Coupons at booking time (POST /coupons/check and POST /bookings with coupon_code).
-- The backend reads coupons and records each use in coupon_redemptions with the
-- service_role key. The limits themselves stay enforced by the
-- enforce_coupon_redemption_limits trigger (V1).
grant select                 on public.coupons            to service_role;
grant select, insert, update on public.coupon_redemptions to service_role;
grant select                 on public.clients            to service_role;
