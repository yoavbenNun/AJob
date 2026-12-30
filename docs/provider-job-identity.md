# Provider candidate employer-link identity (offline, unconnected)

This module is an offline validation boundary for the explicitly approved provider
cohort (7 current Workday sources + 45 additional companies). It is not a scanner,
API client, verification service, job promoter, coverage measurement, or proof
of student eligibility. No production caller is enabled by this change. The caller
must separately verify provider access, scope, freshness, geography, evidence,
eligibility, deduplication against real store, and consent to write.
A syntactically valid link does not prove the posting exists or is open. In
particular, direct employer and ATS automation policy holds remain unchanged.
No direct Workday request, API request, database, or scheduled scan was made to
implement or test this module. Search-index findings and official career page
links are not proof that Goozali actually returned the corresponding URL variant.
Unsupported variants are held, not guessed.

## Identity contract

`trusted_provider_job_identity(company, url)` returns a normalized company,
explicit ID namespace, requisition/position identity, and a tracking-free
employer link, or None. The identity key is company + namespace + requisition
ID; URL spelling, locale, title slug and tracking do not define equality.
For Workday the actual verified tenant/board and issuer-specific requisition
prefix are required, and `/apply` is reduced to the displayed detail link.
A posting suffix (e.g. -1) remains part of the ID; it is not presumed equivalent
to the base ID. Workday case variants are compared case-insensitively. The
original validated detail path spelling is retained for display.
Cross-host equivalence is not inferred; Axonius and Perion employer-owned
Greenhouse detail routes use a prior observed same-posting API crosswalk;
other native/ATS namespaces remain separate until a crosswalk is established.
The caller must never construct a receipt directly from a raw provider boolean.

## Employer route evidence (2026-12-30)

The seven configured source host/board bindings already appear in
config/companies.yaml. KLA's additional Search board was observed in the
search index. The other six use the existing configured board. Indexed
examples establish ID syntax, not current status. The linked evidence is
for human review only; the module makes no requests.

| Company | Evidence or employer linked route | Namespace / ID shape |
|---|---|---|
| NVIDIA | config: nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite | Workday JR numeric |
| Intel | config: intel.wd1.myworkdayjobs.com/External | Workday JR numeric |
| KLA | config: kla.wd1.myworkdayjobs.com/Israel, indexed Search board on same host | Workday numeric |
| Motorola Solutions | config: motorolasolutions.wd5.myworkdayjobs.com/Careers | Workday R numeric |
| Clarivate | config: clarivate.wd3.myworkdayjobs.com/Clarivate_Careers | Workday JREQ numeric |
| Marvell | config: marvell.wd1.myworkdayjobs.com/MarvellCareers | Workday numeric |
| Cisco | config: cisco.wd5.myworkdayjobs.com/Cisco_Careers | Workday numeric |
| Altera | indexed altera.wd1.myworkdayjobs.com/Altera | Workday R numeric |
| Cadence | indexed cadence.wd1.myworkdayjobs.com/External_Careers | Workday R numeric |
| HPE | provider audit Workday hpe.wd5.myworkdayjobs.com/Jobsathpe, and careers.hpe.com/us/en/job/{id} | Separate Workday and native numeric namespaces |
| HP | indexed hp.wd5.myworkdayjobs.com/ExternalCareerSite | Workday numeric or UNI numeric |
| Medtronic | indexed medtronic.wd1.myworkdayjobs.com/MedtronicCareers | Workday R numeric |
| Philips | indexed philips.wd3.myworkdayjobs.com/jobs-and-careers | Workday numeric |
| GE HealthCare | provider audit gehc.wd5.myworkdayjobs.com/GEHC_ExternalSite | Workday R numeric |
| Salesforce | indexed salesforce.wd12.myworkdayjobs.com/External_Career_Site; official https://www.salesforce.com/company/careers/jobs/?country=Israel | Workday and separate employer JR IDs |
| Broadcom | indexed broadcom.wd1.myworkdayjobs.com/External_Career | Workday R numeric |
| Autodesk | indexed autodesk.wd1.myworkdayjobs.com/Ext | Workday year-WD numeric |
| Unity | official https://unity.com/careers/positions links current unitytech.wd1.myworkdayjobs.com/Unity details; indexed posting URL corroborates | Workday JOBREQ numeric |
| Texas Instruments | provider audit edbz.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/{id} | Oracle Recruiting numeric |
| Synopsys | https://careers.synopsys.com/job/raanana/application-engineering-internship/44408/105012317232 | native numeric detail ID |
| IBM | provider audit careers.ibm.com/careers/JobDetail?jobId={id} | required numeric query ID |
| ServiceNow | https://careers.servicenow.com/locations/emea/israel/ and provider audit careers.servicenow.com/jobs/jbr0002611/associate-software-development-engineer-intern/ | native JBR numeric; no legacy ATS assumption |
| Amdocs | https://jobs.amdocs.com/careers/job/563431002497310-junior-software-engineer-israel-nazrat-amdocs-site-?domain=amdocs.com | native 15-digit ID |
| Oracle | https://careers.oracle.com/en/sites/jobsearch/job/349971 | native numeric ID |
| Tower Semiconductor | https://careers.towersemi.com/our-loactions/israel/ links exact job-description/?job_id=9493 | required numeric query ID |
| CEVA | https://www.ceva-ip.com/career/location/israel/ links /career/position/61.778/ | native position UID |
| Astera Labs | prior expansion inventory PR #104, greenhouse board asteralabs | Greenhouse ID |
| NICE | prior expansion inventory PR #104, greenhouse EU board nice | EU Greenhouse ID |
| Axonius | prior expansion inventory PR #104 greenhouse board axonius and employer URL https://www.axonius.com/company/careers/open-jobs?gh_jid=6523611003 | same Greenhouse ID |
| Apiiro | prior expansion inventory PR #104, greenhouse board apiiro | Greenhouse ID |
| Pendo | prior expansion inventory PR #104, greenhouse board pendo | Greenhouse ID |
| Hello Heart | prior expansion inventory PR #104, greenhouse board helloheart | Greenhouse ID |
| At-Bay | prior expansion inventory PR #104, greenhouse board atbayjobs | Greenhouse ID |
| Perion | prior expansion inventory PR #104; exact same job https://perion.com/careers/sales-operations-manager/4734664006/ and Greenhouse perionnetworkltd job 4734664006 | same Greenhouse ID |
| eToro | verified EU greenhouse etoroltd detail path and etoro.com/about/careers/position/{id}/ | independent native and Greenhouse namespaces |
| Aqua Security | https://www.comeet.com/jobs/aquasec/91.001 | Comeet position UID |
| Silverfort | https://www.comeet.com/jobs/silverfort/54.007 | Comeet position UID |
| Coralogix | https://coralogix.com/careers/ and https://www.comeet.com/jobs/coralogix/06.004 | Comeet position UID |
| Pentera | https://www.comeet.com/jobs/pentera/C5.00D | Comeet position UID |
| Camtek | https://www.comeet.com/jobs/camtek/F4.00D and https://www.camtek.com/careers/open-positions/27.678/ | independent native and Comeet namespaces |
| VAST Data | provider audit comeet.com/jobs/vastdata/43.001/{slug}/{position-uid} | Comeet position UID |
| Cyera | https://www.cyera.com/careers-il links https://www.comeet.com/jobs/cyera/17.008/careers/BB.A68 | Comeet position UID |
| Qodo | https://www.qodo.ai/careers/co/tel-aviv/FD.669/research-engineer/all/ and https://www.comeet.com/jobs/qodo/B8.00B | independent native and Comeet namespaces |
| WSC Sports | https://www.comeet.com/jobs/wsc-sports/93.007 | Comeet position UID |
| Nova | https://www.novami.com/comeetitem/c3470/ | native position code |
| Innoviz Technologies | https://innoviz.tech/careers-3/co/business/B7.671/field-application-engineer-fae-israel | native position UID |
| Kaltura | https://corp.kaltura.com/careers/ai-professional-services-engineer/96.37A/ | native position UID |
| Redis | https://redis.io/company/careers/sr-software-engineer-9a000db5-ebc0-4b64-b895-28822ddda5da/ | native UUID |
| Moon Active | https://jobs.ashbyhq.com/moonactive/ employee-linked career board | Ashby UUID |
| Lemonade | https://jobs.ashbyhq.com/Lemonade/ employer-linked career board | Ashby UUID |
| Semperis | https://jobs.ashbyhq.com/semperis/ employer-linked career board | Ashby UUID |
| Valens | https://www.valens.com/position/vi-student/ | HELD: title-only path, no stable non-title position ID |

51 companies have at least one evidence-backed route grammar. One (Valens)
remains in the approved input cohort but has no accepted route. All unknown
host, tenant, path, identity or query variants remain held. This is not
coverage, permission to scrape, or proof of provider-result compatibility.
