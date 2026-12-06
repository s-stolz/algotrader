# Python date and time libraries

Use Python’s [`datetime.time`](https://docs.python.org/3/library/datetime.html#datetime.time.fromisoformat) for strict clock inputs and [python-dateutil](https://dateutil.readthedocs.io/en/stable/tz.html#dateutil.tz.datetime_exists) for daylight-saving checks. Existing pandas consumers can use [`date_range`](https://pandas.pydata.org/docs/reference/api/pandas.date_range.html) for dated indexes.
