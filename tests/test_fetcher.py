import json

from bnbingo import fetcher
from bnbingo.fetcher import get_listing_details, search_listings, set_session_cookie


def test_set_session_cookie_parses_cookie_pairs(mocker):
	mocker.patch.object(fetcher, "AIRBNB_COOKIE", None)
	mocker.patch.object(fetcher, "ACTIVE_COOKIES_DICT", {})
	mocker.patch.dict(fetcher.pyairbnb.search.headers_global, {}, clear=False)
	set_session_cookie(" a=1; b=two=three; bare")
	assert fetcher.AIRBNB_COOKIE == "a=1; b=two=three; bare"
	assert fetcher.ACTIVE_COOKIES_DICT == {"a": "1", "b": "two=three"}
	assert fetcher.pyairbnb.search.headers_global["Cookie"] == "a=1; b=two=three; bare"
	assert fetcher.pyairbnb.search.headers_global["X-CSRF-Without-Token"] == "1"


def test_get_listing_details_cache_hit(mocker, tmp_path):
	"""Verify details are loaded from cache if fresh (within 24 hours)."""
	listing_id = "12345"
	mock_details = {"title": "Cached Listing", "room_id": listing_id}

	# Mock cache path
	mock_listing_cache_dir = tmp_path / "listings"
	mock_listing_cache_dir.mkdir()
	mock_cache_file = mock_listing_cache_dir / f"{listing_id}.json"

	with open(mock_cache_file, "w") as f:
		json.dump(mock_details, f)

	mocker.patch("bnbingo.fetcher.LISTING_CACHE", mock_listing_cache_dir)
	mock_pyairbnb = mocker.patch("bnbingo.fetcher.pyairbnb")

	details = get_listing_details(listing_id)

	assert details == mock_details
	mock_pyairbnb.get_details.assert_not_called()


def test_get_listing_details_cache_expired(mocker, tmp_path):
	"""Verify API is called if cache is older than 24 hours."""
	listing_id = "12345"
	old_details = {"title": "Old Listing"}
	new_details = {"title": "New Listing", "room_id": listing_id}

	mock_listing_cache_dir = tmp_path / "listings"
	mock_listing_cache_dir.mkdir()
	mock_cache_file = mock_listing_cache_dir / f"{listing_id}.json"

	# Write old data
	with open(mock_cache_file, "w") as f:
		json.dump(old_details, f)

	# Manually set file modification time to 2 days ago
	import os
	import time

	past_time = time.time() - (48 * 3600)
	os.utime(mock_cache_file, (past_time, past_time))

	mocker.patch("bnbingo.fetcher.LISTING_CACHE", mock_listing_cache_dir)
	mock_pyairbnb = mocker.patch("bnbingo.fetcher.pyairbnb")
	mock_pyairbnb.get_details.return_value = new_details

	details = get_listing_details(listing_id)

	assert details == new_details
	mock_pyairbnb.get_details.assert_called_once()


def test_search_listings_params(mocker):
	"""Verify search_listings passes correct parameters to pyairbnb."""
	mock_pyairbnb = mocker.patch("bnbingo.fetcher.pyairbnb")
	coords = {"ne_lat": 1, "ne_long": 2, "sw_lat": 3, "sw_long": 4}

	search_listings(
		coords,
		check_in="2026-10-03",
		check_out="2026-10-31",
		min_price=100,
		max_price=200,
	)
	# Verify coordinates and price range were passed
	args, kwargs = mock_pyairbnb.search_all.call_args
	assert kwargs["ne_lat"] == 1
	assert kwargs["ne_long"] == 2
	assert kwargs["price_min"] == 100
	assert kwargs["price_max"] == 200


def test_get_listing_calendar(mocker):
	"""Verify get_listing_calendar executes GraphQL query and returns calendar months."""
	mock_session = mocker.MagicMock()
	mock_response = mocker.MagicMock()
	mock_response.json.return_value = {
		"data": {
			"merlin": {
				"pdpAvailabilityCalendar": {
					"calendarMonths": [
						{
							"month": 11,
							"year": 2026,
							"days": [
								{"calendarDate": "2026-11-01", "available": False},
								{"calendarDate": "2026-11-02", "available": True},
							],
						}
					]
				}
			}
		}
	}
	mock_session.get.return_value = mock_response
	mocker.patch("bnbingo.fetcher._get_session", return_value=mock_session)
	mocker.patch("pyairbnb.api.get", return_value="dummy_key")

	from bnbingo.fetcher import get_listing_calendar

	months = get_listing_calendar("12345", month=11, year=2026, count=1)
	assert len(months) == 1
	assert months[0]["month"] == 11
	assert len(months[0]["days"]) == 2
	assert months[0]["days"][1]["available"] is True
	mock_session.get.assert_called_once()


def test_get_listing_calendar_node_response_and_400_retry(mocker):
	"""Verify get_listing_calendar parses node response and retries on 400 with refreshed hash."""
	mock_session = mocker.MagicMock()
	resp_400 = mocker.MagicMock()
	resp_400.status_code = 400
	resp_200 = mocker.MagicMock()
	resp_200.status_code = 200
	resp_200.json.return_value = {
		"data": {
			"node": {
				"pdpAvailabilityCalendar": {
					"calendarMonths": [
						{
							"month": 12,
							"year": 2026,
							"days": [{"calendarDate": "2026-12-01", "available": True}],
						}
					]
				}
			}
		}
	}
	mock_session.get.side_effect = [resp_400, resp_200]
	mocker.patch("bnbingo.fetcher._get_session", return_value=mock_session)
	mocker.patch("pyairbnb.api.get", return_value="dummy_key")
	mocker.patch(
		"bnbingo.fetcher._get_operation_hash",
		return_value="old_hash_" + "0" * 55,
	)
	mock_refresh = mocker.patch(
		"bnbingo.fetcher._refresh_operation_hash",
		return_value="new_hash_" + "1" * 55,
	)

	from bnbingo.fetcher import get_listing_calendar

	months = get_listing_calendar("12345", month=1, year=2020, count=1)
	assert len(months) == 1
	assert months[0]["month"] == 12
	mock_refresh.assert_called_once_with("StaysPdpAtomicAvailabilityCalendarV2Query")
	assert mock_session.get.call_count == 2


def test_extract_operation_hash():
	"""Verify _extract_operation_hash extracts 64-char sha256 operationId."""
	from bnbingo.fetcher import _extract_operation_hash

	sample_js = (
		"e.default={name:'StaysSearch',type:'query',operationId:'"
		+ ("a" * 64)
		+ "',metadata:{}}"
	)
	assert _extract_operation_hash(sample_js, "StaysSearch") == "a" * 64
	assert _extract_operation_hash(sample_js, "OtherOp") is None


def test_new_pdp_exact_price_parses_undiscounted_response(mocker):
	mocker.patch(
		"bnbingo.fetcher.pyairbnb.price.get",
		return_value={
			"main": {
				"price": "$682\xa0CAD",
				"discountedPrice": None,
				"originalPrice": None,
				"qualifier": "for 4 nights",
				"details": {},
			}
		},
	)
	res = fetcher._new_pdp_exact_price(
		"1618325965739564685", "2026-12-25", "2026-12-29", 4, currency="CAD"
	)
	assert res["amount"] == 682.0
	assert res["orig_amount"] == 682.0
	assert res["discount_pct"] == 0.0
	assert res["nightly"] == 170.5
