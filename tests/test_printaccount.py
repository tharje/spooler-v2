"""The accounting carries the queue job's id across a save/restart."""

from printaccount import PrintAccounting


def test_the_job_id_survives_the_accounting_round_trip():
    a = PrintAccounting(job_id="job-1")
    b = PrintAccounting.from_dict(a.to_dict())
    assert b.job_id == "job-1"


def test_an_accounting_without_a_job_id_round_trips_as_none():
    assert PrintAccounting.from_dict(PrintAccounting().to_dict()).job_id is None
