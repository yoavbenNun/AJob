"""Synthetic-only tests: all IDs below are invented fixture identifiers."""
import socket

import pytest

from src.notifications.provider_job_identity import (
    ADDITIONAL_PROVIDER_COMPANIES,
    PRIORITY_WORKDAY_COMPANIES,
    PROVIDER_COMPANIES,
    canonical_provider_company,
    trusted_provider_job_identity as identity,
)


@pytest.mark.parametrize("company,host,board,req", [
    ("NVIDIA", "nvidia.wd5.myworkdayjobs.com", "NVIDIAExternalCareerSite", "JR9876543"),
    ("Intel", "intel.wd1.myworkdayjobs.com", "External", "JR0987654"),
    ("KLA", "kla.wd1.myworkdayjobs.com", "Israel", "9876543-1"),
    ("Motorola Solutions", "motorolasolutions.wd5.myworkdayjobs.com", "Careers", "R98765"),
    ("Clarivate", "clarivate.wd3.myworkdayjobs.com", "Clarivate_Careers", "JREQ98765"),
    ("Marvell", "marvell.wd1.myworkdayjobs.com", "MarvellCareers", "9876543"),
    ("Cisco", "cisco.wd5.myworkdayjobs.com", "Cisco_Careers", "9876543"),
    ("Altera", "altera.wd1.myworkdayjobs.com", "Altera", "R98765"),
    ("Cadence", "cadence.wd1.myworkdayjobs.com", "External_Careers", "R98765"),
    ("HPE", "hpe.wd5.myworkdayjobs.com", "Jobsathpe", "9876543"),
    ("HP", "hp.wd5.myworkdayjobs.com", "ExternalCareerSite", "UNI9876-2"),
    ("Medtronic", "medtronic.wd1.myworkdayjobs.com", "MedtronicCareers", "R98765-1"),
    ("Philips", "philips.wd3.myworkdayjobs.com", "jobs-and-careers", "987654-1"),
    ("GE HealthCare", "gehc.wd5.myworkdayjobs.com", "GEHC_ExternalSite", "R9876543-1"),
    ("Salesforce", "salesforce.wd12.myworkdayjobs.com", "External_Career_Site", "JR987654"),
    ("Broadcom", "broadcom.wd1.myworkdayjobs.com", "External_Career", "R987654-5"),
    ("Autodesk", "autodesk.wd1.myworkdayjobs.com", "Ext", "26WD987654-2"),
    ("Unity", "unitytech.wd1.myworkdayjobs.com", "Unity", "JOBREQ-9876543"),
])
def test_workday_routes_are_exact_and_equivalent(company, host, board, req):
    a = identity(company, f"https://{host}/en-US/{board}/job/Israel/Software-Intern_{req}")
    b = identity(company.casefold(), f"https://{host.upper()}/en-GB/{board.lower()}/JOB/other-city/other-title_{req.lower()}/apply?utm_source=synthetic&Country=ab123")
    assert a is not None and b is not None
    assert a == b
    assert a.key == (company, "workday", req)
    assert b.canonical_url.startswith(f"https://{host}/")
    assert "?" not in b.canonical_url
    assert not b.canonical_url.lower().endswith("/apply")
    assert identity(company, f"https://{host}/{board}/job/Software-Intern_{req}") == a
    assert identity(company, f"https://{host}/OtherTenant/job/Software-Intern_{req}") is None
    assert identity(company, f"https://private.{host}/{board}/job/Software-Intern_{req}") is None


@pytest.mark.parametrize("company,url,namespace,req", [
    ("Texas Instruments Europe", "https://edbz.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/98765432?source=synthetic", "oracle-recruiting", "98765432"),
    ("Synopsys Inc", "https://careers.synopsys.com/en/job/raanana/example-intern/99/999999999999", "synopsys", "999999999999"),
    ("IBM", "https://careers.ibm.com/careers/JobDetail?jobId=987654&utm_medium=synthetic", "ibm", "987654"),
    ("ServiceNow", "https://careers.servicenow.com/jobs/JBR9876543/example-intern/", "servicenow", "JBR9876543"),
    ("Hewlett Packard Enterprise", "https://careers.hpe.com/us/en/job/9876543/Example-intern", "hpe-career", "9876543"),
    ("Amdocs", "https://jobs.amdocs.com/careers/job/999999999999999-example?domain=amdocs.com", "amdocs", "999999999999999"),
    ("Tower Semiconductor", "https://careers.towersemi.com/job-description/?job_id=9876", "tower", "9876"),
    ("Salesforce", "https://www.salesforce.com/company/careers/jobs/JR987654/example/?bc=OTH", "salesforce-career", "JR987654"),
    ("Astera Labs", "https://job-boards.greenhouse.io/asteralabs/jobs/9999999999", "greenhouse", "9999999999"),
    ("NICE", "https://boards.eu.greenhouse.io/nice/jobs/9999999999", "greenhouse", "9999999999"),
    ("Axonius", "https://boards.greenhouse.io/axonius/jobs/9999999999", "greenhouse", "9999999999"),
    ("Axonius", "https://www.axonius.com/company/careers/open-jobs?gh_jid=9999999999", "greenhouse", "9999999999"),
    ("Apiiro", "https://job-boards.greenhouse.io/apiiro/jobs/9999999999", "greenhouse", "9999999999"),
    ("Pendo.io", "https://job-boards.greenhouse.io/pendo/jobs/9999999999", "greenhouse", "9999999999"),
    ("Hello Heart", "https://job-boards.greenhouse.io/helloheart/jobs/9999999999", "greenhouse", "9999999999"),
    ("At-Bay", "https://job-boards.greenhouse.io/atbayjobs/jobs/9999999999", "greenhouse", "9999999999"),
    ("Perion", "https://job-boards.greenhouse.io/perionnetworkltd/jobs/9999999999", "greenhouse", "9999999999"),
    ("Aqua Security", "https://www.comeet.com/jobs/aquasec/91.001/example/AA.AAA", "comeet", "AA.AAA"),
    ("Silverfort", "https://www.comeet.com/jobs/silverfort/54.007/example/AA.AAA", "comeet", "AA.AAA"),
    ("Coralogix", "https://www.comeet.com/jobs/coralogix/06.004/example/AA.AAA", "comeet", "AA.AAA"),
    ("Pentera", "https://www.comeet.com/jobs/pentera/C5.00D/example/AA.AAA", "comeet", "AA.AAA"),
    ("Camtek", "https://www.comeet.com/jobs/camtek/F4.00D/example/AA.AAA", "comeet", "AA.AAA"),
    ("VAST Data", "https://comeet.com/jobs/vastdata/43.001/example/AA.AAA", "comeet", "AA.AAA"),
    ("eToro", "https://job-boards.eu.greenhouse.io/etoroltd/jobs/9999999999", "greenhouse", "9999999999"),
    ("eToro", "https://www.etoro.com/about/careers/position/9999999999/", "etoro-career", "9999999999"),
    ("Oracle", "https://careers.oracle.com/en/sites/jobsearch/job/999999/", "oracle", "999999"),
    ("Camtek", "https://www.camtek.com/careers/open-positions/AA.AAA/", "camtek-career", "AA.AAA"),
    ("Nova Ltd", "https://www.novami.com/comeetitem/c9999/", "nova-career", "c9999"),
    ("Innoviz Technologies", "https://innoviz.tech/careers-3/co/business/AA.AAA/example", "innoviz-career", "AA.AAA"),
    ("Kaltura", "https://corp.kaltura.com/careers/example/AA.AAA/", "kaltura-career", "AA.AAA"),
    ("Redis", "https://redis.io/company/careers/sr-engineer-00000000-0000-0000-0000-000000000000/", "redis-career", "00000000-0000-0000-0000-000000000000"),
    ("Moon Active", "https://jobs.ashbyhq.com/moonactive/00000000-0000-0000-0000-000000000000", "ashby", "00000000-0000-0000-0000-000000000000"),
    ("Lemonade", "https://jobs.ashbyhq.com/Lemonade/00000000-0000-0000-0000-000000000000?embed=js", "ashby", "00000000-0000-0000-0000-000000000000"),
    ("Semperis", "https://jobs.ashbyhq.com/semperis/00000000-0000-0000-0000-000000000000?action=apply", "ashby", "00000000-0000-0000-0000-000000000000"),
    ("Cyera", "https://www.comeet.com/jobs/cyera/17.008/careers/AA.AAA", "comeet", "AA.AAA"),
    ("Qodo", "https://www.comeet.com/jobs/qodo/B8.00B/example/AA.AAA", "comeet", "AA.AAA"),
    ("Qodo", "https://www.qodo.ai/careers/co/tel-aviv/AA.AAA/example/all/", "qodo-career", "AA.AAA"),
    ("WSC Sports", "https://www.comeet.com/jobs/wsc-sports/93.007/example/AA.AAA", "comeet", "AA.AAA"),
    ("CEVA", "https://www.ceva-ip.com/career/position/AA.AAA/", "ceva-career", "AA.AAA"),
    ("Perion", "https://perion.com/careers/example/9999999999/", "greenhouse", "9999999999"),
])
def test_registered_additional_paths(company, url, namespace, req):
    result = identity(company, url)
    assert result is not None
    assert result.company == canonical_provider_company(company)
    assert result.namespace == namespace
    assert result.requisition_id == req
    assert identity(company, result.canonical_url) == result
    assert identity("NVIDIA", url) is None


def test_equality_preserves_company_namespace_and_exact_requisition():
    base = "https://marvell.wd1.myworkdayjobs.com/MarvellCareers/job/"
    a = identity("Marvell Technology", base + "AI-Intern_9876543")
    assert a
    assert a == identity("Marvell", base + "Software-Intern_9876543/apply")
    assert a != identity("Marvell", base + "AI-Intern_9876544")
    assert a != identity("Marvell", base + "AI-Intern_9876543-1")
    assert a != identity("Cisco", "https://cisco.wd5.myworkdayjobs.com/Cisco_Careers/job/AI-Intern_9876543")
    assert identity("HPE", "https://hpe.wd5.myworkdayjobs.com/Jobsathpe/job/Intern_9876543") != identity(
        "HPE", "https://careers.hpe.com/us/en/job/9876543")
    assert identity("KLA", "https://kla.wd1.myworkdayjobs.com/Israel/job/Intern_9876543") == identity(
        "KLA", "https://kla.wd1.myworkdayjobs.com/Search/job/Intern_9876543")


@pytest.mark.parametrize("url", [
    "",
    "http://marvell.wd1.myworkdayjobs.com/MarvellCareers/job/Intern_9876543",
    "//marvell.wd1.myworkdayjobs.com/MarvellCareers/job/Intern_9876543",
    "https://evil.example@marvell.wd1.myworkdayjobs.com/MarvellCareers/job/Intern_9876543",
    "https://marvell.wd1.myworkdayjobs.com@evil.example/MarvellCareers/job/Intern_9876543",
    "https://marvell.wd1.myworkdayjobs.com:8443/MarvellCareers/job/Intern_9876543",
    "https://marvell.wd1.myworkdayjobs.com.evil.example/MarvellCareers/job/Intern_9876543",
    "https://marvell.wd1.myworkdayjobs.com./MarvellCareers/job/Intern_9876543",
    "https://127.0.0.1/MarvellCareers/job/Intern_9876543",
    "https://[::1]/MarvellCareers/job/Intern_9876543",
    "https://marvell.wd1.myworkdayjobs.com/MarvellCareers/job/../Intern_9876543",
    "https://marvell.wd1.myworkdayjobs.com/MarvellCareers/job/%2e%2e/Intern_9876543",
    "https://marvell.wd1.myworkdayjobs.com/MarvellCareers/job/Intern%2f_9876543",
    "https://marvell.wd1.myworkdayjobs.com\\@evil.example/MarvellCareers/job/Intern_9876543",
    "https://marvell.wd1.myworkdayjobs.com/MarvellCareers/job/Intern_9876543\n",
    "https://marvell.wd1.myworkdayjobs.com/MarvellCareers/job/Intern_9876543#redirect",
    "https://marvell.wd1.myworkdayjobs.com/MarvellCareers/job/Intern_9876543?redirect=https://evil.example",
    "https://marvell.wd1.myworkdayjobs.com/MarvellCareers/job/Intern_9876543?jobId=1234",
    "https://marvell.wd1.myworkdayjobs.com/MarvellCareers/job/Intern_9876543?source=x&SOURCE=y",
    "https://marvell.wd1.myworkdayjobs.com/MarvellCareers/job/Intern",
    "https://marvell.wd1.myworkdayjobs.com/MarvellCareers/job/9876543",
    "https://marvell.wd1.myworkdayjobs.com/MarvellCareers",
    "https://marvell.wd1.myworkdayjobs.com/MarvellCareers/job/Intern_9876543/apply/login",
    "https://marvell.wd1.myworkdayjobs.com/MarvellCareers/job/Intern_9876543/private",
    "https://www.linkedin.com/jobs/view/9876543",
])
def test_unsafe_or_unbound_identity_rejected(url):
    assert identity("Marvell", url) is None


def test_specific_native_and_shared_tenant_boundaries():
    assert identity("Texas Instruments", "https://edbz.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/OTHER/job/987654") is None
    assert identity("Texas Instruments", "https://other.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/987654") is None
    assert identity("Amdocs", "https://jobs.amdocs.com/careers/job/999999999999999?domain=other.example") is None
    assert identity("IBM", "https://careers.ibm.com/careers/JobDetail?jobId=987654&jobId=999999") is None
    assert identity("Aqua Security", "https://www.comeet.com/jobs/aquasec/00.000/example/AA.AAA") is None
    assert identity("Silverfort", "https://www.comeet.com/jobs/aquasec/91.001/example/AA.AAA") is None
    assert identity("VAST Data", "https://www.comeet.com/jobs/vastdata/43.001") is None
    assert identity("NICE", "https://boards.greenhouse.io/nice/jobs/9999999999") is None
    assert identity("Astera Labs", "https://job-boards.greenhouse.io/pendo/jobs/9999999999") is None
    assert identity("Astera Labs", "https://job-boards.greenhouse.io/asteralabs/jobs/9999999999?gh_jid=1234") is None
    assert identity("Axonius", "https://www.axonius.com/company/careers/open-jobs?gh_jid=9999999999") == identity("Axonius", "https://boards.greenhouse.io/axonius/jobs/9999999999")
    assert identity("Perion", "https://perion.com/careers/example/9999999999") == identity("Perion", "https://job-boards.greenhouse.io/perionnetworkltd/jobs/9999999999")


def test_cohort_does_not_fuzzily_expand_and_is_offline(monkeypatch):
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("network"))
    assert len(PRIORITY_WORKDAY_COMPANIES) == 7
    assert len(ADDITIONAL_PROVIDER_COMPANIES) == 45
    assert len(PROVIDER_COMPANIES) == 52
    assert canonical_provider_company("marvell technology") == "Marvell"
    assert canonical_provider_company("Marvell Technology Ltd") is None
    assert canonical_provider_company("HP") != canonical_provider_company("Hewlett Packard Enterprise")
    assert canonical_provider_company("Nova Ltd") == "Nova"
    assert canonical_provider_company("Valens Semiconductor") == "Valens"
    assert canonical_provider_company("Workday") is None
    assert identity("F5", "https://ffive.wd5.myworkdayjobs.com/f5jobs/job/Intern_9876543") is None
    assert identity("CEVA", "https://careers.example.com/Intern_9876543") is None
    assert identity("Valens Semiconductor", "https://www.valens.com/position/example/") is None
    assert identity("NVIDIA", "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/Intern_R98765") is None
