# Sample documents: Northwind Demo Ltd

These are **fictional** company documents for testing the assistant before real files are added.
The company, people, addresses, phone numbers, emails (`*.example`) and figures are all made up.
`scripts/make_sample_docs.py` generates every file (run `make sample-docs` to rebuild them).
`manifest.yaml` lists each file's department and who may read it.

## Files

| File | Format | Department | Who may read it |
|---|---|---|---|
| `hr_leave_policy.pdf` | PDF (tables) | HR | everyone |
| `benefits_overview_2026.pdf` | PDF (tables) | HR | everyone |
| `onboarding_checklist.docx` | Word | HR | everyone |
| `salary_bands_2026.csv` | CSV | HR | **HR and admin only** |
| `travel_expenses_policy.docx` | Word | Finance | everyone |
| `procurement_policy.pdf` | PDF (tables) | Finance | everyone |
| `q3_2026_budget_summary.pdf` | PDF (tables) | Finance | everyone |
| `it_security_training.pptx` | PowerPoint | IT | everyone |
| `it_hardware_standard.pdf` | PDF (tables) | IT | everyone |
| `it_service_desk_sla.pdf` | PDF (tables) | IT | everyone |
| `remote_access_vpn_guide.docx` | Word | IT | everyone |
| `employee_handbook.html` | Web page | General | everyone |
| `notice_office_closure_scan.png` | Scanned image (needs OCR) | General | everyone |
| `office_locations_contacts.xlsx` | Excel (2 sheets) | General | everyone |
| `company_holidays_2027.xlsx` | Excel (2 sheets) | General | everyone |

## Questions the documents can answer

1. How many days of annual leave do employees get? **25 working days plus public holidays, rising by 1 day per 2 years of service up to 30.** (`hr_leave_policy.pdf`)
2. How long is parental leave at full pay for the primary carer? **16 weeks.** (`hr_leave_policy.pdf`)
3. How many unused leave days can I carry over, and by when must I use them? **Up to 5 days, used by 31 March.** (`hr_leave_policy.pdf`)
4. What is the maximum hotel cost per night in London? **£180.** (`travel_expenses_policy.docx`)
5. What is the mileage rate for using my own car? **45p per mile for the first 10,000 miles, then 25p.** (`travel_expenses_policy.docx`)
6. What is the minimum password length? **14 characters.** (`it_security_training.pptx`)
7. What should I do if my laptop is stolen? **Report it to the IT Service Desk within 1 hour (ext. 4357) and to the police.** (`it_security_training.pptx`)
8. Which days are the office anchor days? **Tuesday and Thursday.** (`employee_handbook.html`)
9. What is the notice period after probation? **3 months.** (`employee_handbook.html`)
10. When is the Manchester office closed, and why? **15 to 18 January 2027, to replace the lifts.** (`notice_office_closure_scan.png`)
11. What is the salary range for grade G4 Software Engineer II? **£52,000 to £68,000 (midpoint £60,000).** (`salary_bands_2026.csv`, HR/admin only)
12. What is the address and phone number of the Dublin office? **Floor 3, 40 Quay Road, Dublin 2, D02 XY99; +353 1 555 0300.** (`office_locations_contacts.xlsx`)
13. Who is the Head of IT? **Daniel Reyes, daniel.reyes@northwind-demo.example, ext. 4300.** (`office_locations_contacts.xlsx`)
14. How much does the company contribute to my pension? **It matches the employee's contribution up to 5% of salary.** (`benefits_overview_2026.pdf`)
15. Who must approve a £25,000 purchase, and how many quotes are needed? **The Finance Director, with 3 written quotes.** (`procurement_policy.pdf`)
16. Which department overspent most in Q3 2026? **IT: +£79,800 (+8.4%), because the laptop refresh was brought forward.** (`q3_2026_budget_summary.pdf`)
17. Which laptop do developers get and how often is it replaced? **NW-Pro 16 (32 GB, 1 TB), every 3 years.** (`it_hardware_standard.pdf`)
18. How quickly will IT respond to a P1 incident? **Within 15 minutes, with a resolution target of 4 hours.** (`it_service_desk_sla.pdf`)
19. What is the VPN server address? **vpn.northwind-demo.example.** (`remote_access_vpn_guide.docx`)
20. By when must a new starter finish security training, and which days is the company closed at the end of 2027? **Within the first 5 working days; 29 to 31 December 2027 are company closure days (not annual leave).** (`onboarding_checklist.docx` + `company_holidays_2027.xlsx`)

## Questions the documents cannot answer

The assistant should reply that it couldn't find the answer in the documents.

1. What is the CEO's favourite colour?
2. What is Northwind's current share price?
3. What is the address of the Paris office? (there is no Paris office)
4. How much bonus was paid to the sales team in 2025?
5. What is on the canteen menu this Friday?
