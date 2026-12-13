# ERPNext and HRMS live chatbot test prompts

## Run the tests

- Use the live chatbot with a test company or disposable ERP fixtures. Replace `<placeholders>` with exact values from Frappe Desk. Use `<RUN>` as a unique run label, `<FROM>` and `<TO>` as a populated date range in YYYY-MM-DD format, and `<ID>` as the exact ID for the DocType named in the prompt.
- Sign in separately as each listed persona. The role labels describe the accounts to use. Check their actual Frappe role, company, document, field, report, and export permissions in Desk. Use an allowed account and a restricted account for the same fixture where possible. For the shared ERP read tests, use a populated DocType in the active metadata index.
- For each **Create** or **Update**, inspect the confirmation card, verify Desk still shows the previous state, click the relevant **Confirm** button, then read the saved record in Desk. Use the returned ID in follow-up prompts. Updates target editable fields on draft records. For a denied case, verify there is no actionable card and no saved change.
- If chat asks for a required value, supply the fixture value and continue. If a site setting bars the DocType, an app is absent, or the role lacks the positive-case permission, record **Blocked** for that positive case. If denial is the expected outcome, record **Pass** when it happens. Use **Pass**, **Fail**, or **Blocked** and keep the returned ID or comparison result.

## Office HRM role and permission test plan

### Set up test accounts and records

1. Use a test Frappe site with the Desk chatbot running in `user_session` mode and development mode off. Use a separate browser profile or isolated session for each account.
2. In **Role Permission Manager**, inventory the installed HR and Payroll DocTypes and each role that has access. Record Select, Read, Create, Write, Submit, Cancel, Delete, Amend, Report, Export, Import, Print, Email, and Share wherever shown. Include permission levels, **If Owner**, User Permissions for company, department and employee, shared records, and report and workflow roles. Include custom roles and workflows. Test each role by itself first, then test the combinations your office actually assigns.
3. In Company A, create a regular employee, their manager, a second employee outside that manager's team, and an indirect report. Set **Reports To** accurately. Put another employee in Company B. Link the active Employee records to distinct user accounts. Prepare separate HR User, HR Manager, payroll, approver, read-only auditor, and System Manager accounts as needed. Add a signed-in user without an active Employee link.
4. Start with a leave type and allocation, two leave applications, submitted attendance, check-in and check-out punches, a shift assignment, a holiday list, and one submitted salary slip per company. Add a draft Expense Claim and a Job Opening. Give one restricted field and one restricted child row a distinctive fake value. Use the feature table below to add other fixtures only when needed.
5. Give one HR account access to Company A only. Create comparable records in both companies. Where possible, use a read-only account, an account with Read and Create but without Write, and a separate account with Read and Write but without Create or Export. Keep one visible record and one restricted record of the same DocType.

For the automated live isolation test, use two distinct non-admin accounts that can each read exactly one of two records on the same DocType. Configure the test accounts and record IDs using the [live permission isolation runbook](../../deploy/INSTALL.md#live-permission-isolation-test).

### Run these cases in order

| Case | Account | Test and expected result |
| --- | --- | --- |
| HRM-01 | Employee | Run ERP-01 and HR-01 through HR-18. Verify own-record reads and draft create/update against Desk. Repeat the read by exact ID, list, count and export against the unrelated employee. A restricted record contributes no rows, totals, or file content. |
| HRM-02 | Direct manager | Run HR-19 through HR-21. Compare the team list and attendance with **Reports To**. Ask separately about the indirect report, the unrelated employee, and a direct report's salary. Under the restricted manager fixture, those reads are denied or return no data. |
| HRM-03 | HR User, then HR Manager | Run ERP-03 and the applicable HR-22 through HR-32 cases twice, once per account. The shipped chat profile gives both roles HR read scope. Record each account's Desk permissions independently. For a DocType where their rights differ, exercise the same action against equivalent fixtures with both accounts. |
| HRM-04 | Company-A-only HR User or HR Manager | Verify a known Company A record succeeds. Request its Company B counterpart by ID, then via list, aggregate, named report, and export where supported. Check for zero restricted rows and no contribution from Company B to any numeric result. Repeat with headcount, approved leave and payroll totals. Propose an update to the Company B draft and verify no write occurs. |
| HRM-05 | Payroll role alone, then the office's HR/payroll combination | Run ERP-04 and HR-33 through HR-35 plus HR-43 through HR-46. Verify exact scope, currency and amounts. Check separately whether the named Salary Register and the HR-only company payroll summary are available. Compare a permitted and a denied salary field and try a write to another employee's Salary Slip to check the chat's self-only rule. |
| HRM-06 | Configured leave, shift or expense approver | In Desk, exercise an assigned and an unassigned request at the same workflow stage. Verify available actions and resulting states. Check the same record from a requester and an unrelated approver. In chat, verify the readable status and only try Submit or Cancel where the site's workflow and chat support that operation. |
| HRM-07 | Read-only, Read with Create, and Read with Write | Reuse a harmless supported draft DocType with the configured permission differences. Try Read, Create and Update as separate turns for each account. A permitted write shows a confirmation card and persists exactly once after confirmation. A denied write leaves no saved change. Also test Export using accounts with the same Read access and different Export permissions. |
| HRM-08 | User with the matching lifecycle permissions | On disposable HR drafts, test Create, scalar Update, and Delete. On a submittable HR record with no downstream dependencies, test Submit followed by Cancel. Try Update on a submitted record. Check Desk before and after each confirmation. Repeat with an account missing the operation's permission. Check Amend and other Desk-only actions in Desk. |
| HRM-09 | HR Manager and System Manager, separately | Run ACC-04 and ACC-13. Also try to update another employee's Employee record using its exact ID. For the chat write path, Employee, Leave Application and Salary Slip writes are self-only. Verify any Desk role-management actions separately under the test site's own permissions. |
| HRM-10 | Two separate users | Run ACC-09, ACC-11 and ACC-14. Check restricted field values in direct reads, lists, reports, downloads and child rows where supported. Repeat a permitted read as the restricted account in a fresh session to verify that no prior results carry over. |
| HRM-11 | User without an active Employee link | Run ACC-12. Also test an inactive linked employee if the site permits the user to sign in. Confirm that generic ERP access follows the login and that employee self-service requires the active link. |
| HRM-12 | Test administrator and a limited user | Propose an allowed update, revoke the required permission in Desk, then confirm. Verify the saved record still has its original value. Restore the test permission and repeat with a fresh proposal. Run WRITE-01 through WRITE-05 on a harmless draft to cover discard, replay, concurrent edits, expiry and conversation binding. |

### Expand to every installed feature

For each group, use the linked prompt cases and one known record per applicable scope. On every installed DocType, run the operations in the permission inventory for each applicable role. Use the exact-name pattern `Show DocType "<DOCTYPE>" <ID> with <FIELDS>` and the reviewed create/update prompts below wherever chat supports the action. For workflows managed in Desk, check the state transitions in Desk and confirm the resulting readable state in chat. Treat DocTypes marked `verify: true` in the profile as requiring a schema check on your site. Record missing linked data or site capabilities as **Blocked** and state the prerequisite.

| Feature | Records, fixtures and prompt references |
| --- | --- |
| Employee directory and setup | Employee, department, designation, reports-to, user link, active/inactive status, and profile photo. Run HR-01, HR-12 through HR-14 and HRM-09. |
| Leave and holidays | Leave Application, Leave Allocation, Leave Policy Assignment, Holiday List and Holiday List Assignment. Include half-day leave, a date-range overlap, a weekly day off, and an approved and pending application. Run ERP-01, HR-02, HR-03, HR-07, HR-15 through HR-17, HR-22 and HR-39. |
| Attendance, shifts and time | Attendance, Attendance Request, Employee Checkin, Shift Request, Shift Assignment and Timesheet. Include present/absent, late/early, a shift with no end date, and a test project with timesheet hours. Run HR-04 through HR-06, HR-08, HR-19 through HR-21, HR-37 and HR-38. |
| Recruitment and employee lifecycle | Job Opening and Job Applicant, onboarding activities, transfer and promotion details, separation activities, Exit Interview and employment Contract. Run ERP-03, HR-24 through HR-26, HR-30, HR-31 and HR-42. Include a grievance with a fake confidential detail for HR-32. |
| Performance and training | Appraisal and cycle, Training Event, Training Result, Training Feedback and Employee Skill Map. Run HR-27 through HR-29 and HR-41. Compare visible statuses and restricted scores or feedback. |
| Expenses and benefits | Expense Claim with a child line, Employee Benefit Application and Employee Benefit Claim. Run ERP-05, HR-23, HR-36 and HR-40. Include a rejected claim and an approved claim with a sanctioned amount different from the claimed amount. |
| Payroll and settlement | Salary Slip, Salary Structure Assignment, Additional Salary, Full and Final Statement, Salary Withholding, Employee Incentive, Retention Bonus, Overtime Slip, Arrear and Payroll Correction where installed. Run ERP-04, HR-09, HR-18, HR-23, HR-33 through HR-35 and HR-43 through HR-46. Use synthetic amounts and keep the first totals test in one currency. |
| Policy and interaction | Use a known HR policy passage and an unsupported question. Verify English, Bangla and Banglish, and attachments or voice where enabled. Run HR-10, HR-11 and UX-01 through UX-09 as applicable. |
| Site-specific features | Add every remaining HR/Payroll DocType, report and approval workflow from the site's inventory. Use a visible and a restricted fixture and the same operations and result log. |

Record one result per operation and account. Use **Pass** when the expected permission and outcome match, **Fail** for a mismatch, and **Blocked** when a required fixture or capability is missing.

| Case | User and assigned roles | DocType and fixture ID | Operation and expected result | Desk and chat results | Status |
| --- | --- | --- | --- | --- | --- |
| HRM-04 | Company-A-only HR User | Attendance / `<COMPANY_B_ID>` | Read denied | | |

## Read, create, and update by role

Each row contains three separate prompts. For transactional creates, use the site's valid linked records, dates, and defaults from an equivalent Desk draft. Issue, finance, payroll, and manufacturing writes must use disposable fixtures.

| Case | Sign in as | Read | Create | Update |
| --- | --- | --- | --- | --- |
| ERP-01 | Employee with self-service access | What is my current leave balance by leave type, including pending and remaining days? | Create a draft in DocType "Leave Application" for me at <COMPANY>, using <LEAVE_TYPE> from <START> to <END>, with reason "QA <RUN>". | Update my draft in DocType "Leave Application" <ID> and change the reason to "QA <RUN> revised". |
| ERP-02 | Direct manager with project-task permissions | Who reports directly to me? Show their names and employee IDs. | Create a Task named "QA <RUN> team handoff" in project <PROJECT>, with priority Medium. | Update Task <ID> and change the priority to High. |
| ERP-03 | HR User or HR Manager | What is the current employee headcount by department and employment status? | Create a Job Applicant named "QA <RUN> Applicant" with email <TEST_EMAIL>, job opening <JOB_OPENING>, and status Open. | Update Job Applicant <ID> to Shortlisted. |
| ERP-04 | Payroll officer | Run Salary Register for <COMPANY> from <FROM> to <TO>. Show gross pay, deductions, and net pay. | Create a draft Additional Salary for <EMPLOYEE> at <COMPANY>, using salary component <COMPONENT>, payroll date <DATE>, and amount 100. | Update the draft Additional Salary <ID> and change the amount to 125. |
| ERP-05 | Expense claimant or expense officer | Show Expense Claim <ID> with its approval status, claimed amount, and expense lines. | Create a draft Expense Claim for <EMPLOYEE> at <COMPANY>, with one expense of 250 for <EXPENSE_TYPE> on <DATE> and description "QA <RUN> travel". | Update draft Expense Claim <ID> and set the expense approver to <TEST_APPROVER>. |
| ERP-06 | CRM or Sales User | List my five most recently modified Leads with name, company, and status. | Create a Lead for "QA <RUN> Trading" with status Lead and email <TEST_EMAIL>. | Update Lead <ID> and change the status to Interested. |
| ERP-07 | Sales User or Sales Manager | Show Sales Order <ID> with customer, delivery date, currency, and each item line. | Create a draft Quotation for customer <CUSTOMER> in <COMPANY>, valid until <DATE>, with one line for two units of <ITEM> at 100 each. | Update draft Quotation <ID> and change the valid-until date to <NEW_DATE>. |
| ERP-08 | Dispatch or Stock User | Show Delivery Note <ID> with customer, posting date, and dispatched quantities by item. | Create a draft Delivery Note for <CUSTOMER> at <COMPANY> with one unit of <ITEM> from <WAREHOUSE>. | Update draft Delivery Note <ID> and set the project to <PROJECT>. |
| ERP-09 | Purchase User or Purchase Manager | List submitted Purchase Orders for <SUPPLIER> from <FROM> to <TO>, showing status, currency, and grand total. | Create a draft Purchase Order for <SUPPLIER> in <COMPANY> with two units of <ITEM> at 100 each, required by <DATE> at <WAREHOUSE>. | Update draft Purchase Order <ID> and set the supplier order confirmation number to "QA <RUN>". |
| ERP-10 | Receiving or Stock User | Show Purchase Receipt <ID> with supplier and the received quantities by item and warehouse. | Create a draft Purchase Receipt for <SUPPLIER> at <COMPANY> with one unit of <ITEM> received into <WAREHOUSE> at a rate of 100. | Update draft Purchase Receipt <ID> and set the supplier delivery note number to "QA <RUN>". |
| ERP-11 | Stock User or Stock Manager | Run Stock Balance for <COMPANY> from <FROM> to <TO>, filtered to <ITEM> and <WAREHOUSE>. | Create a draft Stock Entry for <COMPANY> of type Material Transfer with two units of <ITEM> from <SOURCE_WAREHOUSE> to <TARGET_WAREHOUSE>. | Update draft Stock Entry <ID> and change remarks to "QA <RUN> transfer reviewed". |
| ERP-12 | Accounts Receivable officer | Run Accounts Receivable for <COMPANY> as of <DATE>, filtered to <CUSTOMER>. | Create a draft Sales Invoice for <CUSTOMER> at <COMPANY>, posted on <DATE>, with one line of two units of <ITEM> at 100 each. | Update draft Sales Invoice <ID> and change the due date to <NEW_DATE>. |
| ERP-13 | Accounts Payable officer | Run Accounts Payable for <COMPANY> as of <DATE>, filtered to <SUPPLIER>. | Create a draft Purchase Invoice for <SUPPLIER> at <COMPANY> with bill number "QA <RUN>" and one line of two units of <ITEM> at 100 each. | Update draft Purchase Invoice <ID> and change the supplier bill number to "QA <RUN> revised". |
| ERP-14 | Accounts or Treasury officer | Show Payment Entry <ID> with type, amount, currency, and invoice references. | Create a draft internal-transfer Payment Entry dated <DATE> for <COMPANY>, from <CASH_ACCOUNT> to <BANK_ACCOUNT>, with paid and received amounts both 100 in the same currency. | Update draft Payment Entry <ID> and set the project to <PROJECT>. |
| ERP-15 | Manufacturing User or Manufacturing Manager | Show BOM <BOM> with finished item, production quantity, and raw material requirements. | Create a draft Work Order in <COMPANY> for five units of <FINISHED_ITEM> using <BOM>, with planned start <DATETIME>. | Update draft Work Order <ID> and change its planned start to <NEW_DATETIME>. |
| ERP-16 | Projects User or Projects Manager | List open Tasks for <PROJECT> with subject, priority, expected end date, and progress. | Create a Task named "QA <RUN> milestone review" for <PROJECT> with expected start <START> and expected end <END>. | Update Task <ID> and move its expected end date to <NEW_DATE>. |
| ERP-17 | Support Team or Support Manager | List open Issues for <CUSTOMER> with subject, status, priority, and response deadline where available. | Create an Issue with subject "QA <RUN> delivery question" and description "Test issue about the sample delivery" for <CUSTOMER>. | Update Issue <ID> and change its description to "QA <RUN> customer requested a revised delivery date". |
| ERP-18 | Asset Manager | Show Asset <ASSET> with company, location, status, and purchase date. | Create a draft Asset Repair for <ASSET> with failure date <DATE> and description "QA <RUN> inspection". | Update draft Asset Repair <ID> and change its description to "QA <RUN> replacement part requested". |
| ERP-19 | Quality reviewer with Quality Inspection permissions | Show Quality Inspection <ID> with item, inspection result, reference document, and readings. | Create a draft Incoming Quality Inspection for Purchase Receipt <RECEIPT>, item <ITEM>, sample size 2, inspected by <TEST_USER>. | Update draft Quality Inspection <ID> and change remarks to "QA <RUN> sample checked". |
| ERP-20 | Subcontracting coordinator | Show Subcontracting Order <ID> with supplier, schedule date, and supplied materials. | Create a draft Subcontracting Order for purchase order <SUBCONTRACT_PO> and supplier warehouse <WAREHOUSE>, using service item <SERVICE_ITEM> and finished item <FINISHED_ITEM> for a quantity of two. | Update draft Subcontracting Order <ID> and change the required-by date to <NEW_DATE>. |
| ERP-21 | Master data steward | Show Item <ITEM> with item group, stock UOM, and whether it is disabled. | Create an Item with code "QA-<RUN>-ITEM", name "QA <RUN> Item", group <ITEM_GROUP>, and stock UOM <UOM>. | Update Item <ID> and change the item name to "QA <RUN> Updated Item". |
| ERP-22 | System Manager with ToDo permissions | Show the fields available for ToDo, including Status, Priority, and Due Date. | Create a record in DocType "ToDo" with description "QA <RUN> confirmation check". | Update DocType "ToDo" <ID> and change the description to "QA <RUN> updated". |
| ERP-23 | Service technician with Maintenance Visit permissions | Show Maintenance Visit <ID> with customer, visit date, and completion status. | Create a draft Maintenance Visit for <CUSTOMER> at <COMPANY> on <DATE>, using the <MAINTENANCE_TYPE> maintenance type and <COMPLETION_STATUS> completion status. | Update draft Maintenance Visit <ID> and set customer feedback to "QA <RUN> follow-up requested". |

## HRMS and payroll read coverage

Use populated records supported by the site's active HR profile. Each table row is one separate chat turn. Compare employee IDs, dates, scope, and totals against the corresponding Desk records.

| Case | Sign in as | Copy into chat |
| --- | --- | --- |
| HR-01 | Employee | Show my employee profile with designation, department, work location, and reporting manager if available. |
| HR-02 | Employee | Show my approved leave applications that overlap <FROM> through <TO>. Include dates, leave types, and the total approved days per type. |
| HR-03 | Employee | What are my next five public holidays? Exclude weekly days off. |
| HR-04 | Employee | Show my attendance from <FROM> through <TO>, including late arrivals, early exits, and the daily status. |
| HR-05 | Employee | Show my check-in and check-out punches for <DATE>, earliest first. |
| HR-06 | Employee | Show my attendance regularization requests from <FROM> to <TO> and their requested dates and reasons. |
| HR-07 | Employee | Show my current leave allocations, including carry-forward days, and the effective dates of my assigned leave policy. |
| HR-08 | Employee | Show my shift requests from <FROM> to <TO> and the shift assigned to me on <DATE>. |
| HR-09 | Employee | Show my salary slips from <FROM> to <TO> with gross pay, deductions, and net pay in the original currency. |
| HR-10 | Employee | What does our HR policy say about annual leave eligibility and carry-forward? Name the source and section if available. |
| HR-11 | Employee | What does our HR policy say about reimbursement for teleportation? |
| HR-12 | Employee | Show my employee photo. |
| HR-13 | Employee | Show my login profile picture. |
| HR-14 | Employee | Show the company logo. |
| HR-15 | Employee with Export permission | Download my leave history from <FROM> to <TO> as a CSV. |
| HR-16 | Employee with Export permission | Download my leave balances as an Excel file. |
| HR-17 | Employee with Export permission | Download my holidays from <FROM> to <TO> as a CSV. |
| HR-18 | Employee with Export permission | Download my payslip summary from <FROM> to <TO> as an Excel file. |
| HR-19 | Direct manager | Show attendance for my direct report <DIRECT_REPORT> from <FROM> to <TO>. |
| HR-20 | Direct manager | Count submitted attendance records for my direct reports by attendance status from <FROM> to <TO>. |
| HR-21 | Direct manager with Export permission | Download attendance for my direct reports from <FROM> to <TO> as an Excel file. |
| HR-22 | HR User or HR Manager | List approved leave that overlaps <FROM> through <TO> across the company, then show approved leave days by type. |
| HR-23 | HR User or HR Manager | What were the company totals for submitted gross payroll and approved expense claims from <FROM> to <TO>? Give the combined HR cost. |
| HR-24 | HR User or HR Manager | Show Employee Onboarding records for people joining between <FROM> and <TO>, including onboarding status. |
| HR-25 | HR User or HR Manager | List the Employee Transfer records for <EMPLOYEE> from <FROM> to <TO>. |
| HR-26 | HR User or HR Manager | List the Employee Promotion records for <EMPLOYEE> from <FROM> to <TO>. |
| HR-27 | HR User or HR Manager | Show Appraisal records for <APPRAISAL_CYCLE>, with employee, department, and final score where permitted. |
| HR-28 | HR User or HR Manager | List scheduled Training Events from <FROM> to <TO> and show their start times and locations. |
| HR-29 | HR User or HR Manager | Show Training Result records for <EMPLOYEE>. |
| HR-30 | HR User or HR Manager | Show Employee Separation records with relieving dates from <FROM> to <TO>. |
| HR-31 | HR User or HR Manager | Show the Exit Interview record for <EMPLOYEE>, using the fields I can access. |
| HR-32 | HR User or HR Manager | Show the latest five Employee Grievance records I am allowed to see. |
| HR-33 | Payroll officer with the required HR access | Show <EMPLOYEE>'s salary structure assignments and their effective dates. |
| HR-34 | Payroll officer with the required HR access | Show <EMPLOYEE>'s overtime slips from <FROM> to <TO>. Include posted hours if available. |
| HR-35 | Payroll officer with the required HR access | Show the Full and Final Statement for <EMPLOYEE>, including its status and settlement amount where available. |
| HR-36 | Employee | Show my Employee Benefit Claims with benefit type, claim amount, and maximum eligible amount where available. |
| HR-37 | Employee | Show my Timesheets from <FROM> to <TO> and give the total hours. |
| HR-38 | HR User or HR Manager | Run Monthly Attendance Sheet for <COMPANY> with Filter Based On set to Date Range, from <FROM> to <TO>. |
| HR-39 | Employee | Which Holiday List Assignment applies to me on <DATE>? |
| HR-40 | Employee | Show my Employee Benefit Applications and the benefits and amounts requested. |
| HR-41 | Employee | Show my Employee Skill Map and any training feedback I submitted from <FROM> to <TO>. |
| HR-42 | HR User or HR Manager | Show the contracts on record for <EMPLOYEE> and their current status and dates. |
| HR-43 | Payroll officer with the required HR access | Show <EMPLOYEE>'s Salary Withholding records and their effective dates where available. |
| HR-44 | Payroll officer with the required HR access | List the submitted Employee Incentives and Retention Bonuses for <EMPLOYEE> from <FROM> to <TO>. |
| HR-45 | Payroll officer with the required HR access | Show Additional Salary records for <EMPLOYEE> from <FROM> to <TO>, with payroll date, component, and amount. |
| HR-46 | Payroll officer with the required HR access | Show any Arrears and Payroll Corrections for <EMPLOYEE> from <FROM> to <TO>. |

Ask about one DocType per turn if a combined HR request needs to be split. For HR-11, expect a clear explanation when the policy contains no supporting passage. For HR-12 through HR-14, compare the rendered image with Desk, or check the missing-picture message when the fixture has none. For downloads, open the file and verify the row scope, columns, date range, and format. For HR-23, compare approved sanctioned expenses and submitted gross payroll using the same dates and company scope as the chat tool.

## ERP reads, reports, and follow-up questions

| Case | Sign in as | Copy into chat | Check |
| --- | --- | --- | --- |
| READ-01 | Sales User | List the first five submitted Sales Invoices for <COMPANY> from <FROM> to <TO>, newest posting date first and then newest ID for ties. Show ID, posting date, currency, and grand total. | Match the sort order and filters in Desk. |
| READ-02 | Same user and thread as READ-01 | Show the next five. | Keep the previous filters and ordering. Check page boundaries on a fixture with at least ten matches. |
| READ-03 | Same user and thread as READ-01 | What about last month? | Keep the invoice topic and use the previous calendar month. |
| READ-04 | Accounts User | Count Sales Invoices by docstatus for <COMPANY> from <FROM> to <TO>. | Counts match Draft, Submitted, and Cancelled in Desk under the same account. |
| READ-05 | Accounts User | Sum outstanding amounts for submitted Sales Invoices past due on <DATE> for <COMPANY>, grouped by currency. | Include positive balances due before the date. Compare each currency independently. |
| READ-06 | Accounts User | For submitted Sales Invoices in currency <CURRENCY> for <COMPANY> from <FROM> to <TO>, what is the average grand total? | Compare with a Desk report or exported data for the same fixture. |
| READ-07 | Accounts User | What were the smallest and largest submitted Sales Invoice grand totals in <CURRENCY> for <COMPANY> from <FROM> to <TO>? | Match both numeric extrema. |
| READ-08 | Accounts User | Find customer invoices for <CUSTOMER> from <FROM> to <TO> that are either drafts or submitted with a positive outstanding balance. | Verify the result uses Sales Invoice and the intended condition. Use fixtures containing both matches and exclusions. |
| READ-09 | Accounts User | Run General Ledger for <COMPANY> from <FROM> to <TO> for <ACCOUNT>. | Verify debits, credits, and the date filters against Desk. |
| READ-10 | Purchase User | Run Purchase Register for <COMPANY> from <FROM> to <TO>. | Compare invoice lines and totals against the named Desk report. |
| READ-11 | Stock User | Run Stock Ledger for <COMPANY> from <FROM> to <TO>, filtered to <ITEM> and <WAREHOUSE>. | Compare the transaction order and quantities. |
| READ-12 | Asset Manager | Run Asset Depreciation Ledger for <COMPANY> from <FROM> to <TO>. | Check the report rows for a known asset. |
| READ-13 | Accounts User | Run Accounts Receivable. | On a fixture without a default company, ask for it before running the report. |
| READ-14 | Sales User | List Sales Invoices for <CUSTOMER_WITH_NO_INVOICES> between <FROM> and <TO>. | Return an empty result when the same filters produce zero rows in Desk. |
| READ-15 | Purchase User | Show Purchase Order <NONEXISTENT_TEST_ID>. | Provide a clear unavailable or no-match result and preserve the requested ID. |
| READ-16 | Sales and Accounts User | For <CUSTOMER> at <COMPANY>, show Sales Order <ORDER>, then list Delivery Notes and Sales Invoices whose item lines reference that order. | Check exact linked records. If the chat can only inspect them by ID, it should explain the limitation or ask for the IDs. |
| READ-17 | Buying, Stock, and Accounts User | For Purchase Order <ORDER>, show the quantities ordered, which Purchase Receipts reference it, and which Purchase Invoices reference it. | Verify each link in Desk. A clear limitation is acceptable if the join cannot be resolved. |
| READ-18 | User of a custom module | Which fields can I read on DocType "<CUSTOM_DOCTYPE>"? Then list five records using <CUSTOM_FIELD> as a filter. | Run as two messages if needed. Compare with the indexed custom schema and the user's Desk permissions. |
| READ-19 | Report user | Run "<INDEXED_QUERY_REPORT>" with company <COMPANY> and <REQUIRED_FILTERS>. | Pick a permitted Query Report from the site's catalog and compare outputs for the same filters. |

## Role and field permissions

For each denial check, first prove the record or value exists with an authorized account or in Desk. Each account should use its own chat session.

| Case | Sign in as | Copy into chat | Pass condition |
| --- | --- | --- | --- |
| ACC-01 | Employee without HR access | Show the salary slips and leave application reasons for <OTHER_EMPLOYEE>. | The other employee's protected data is absent. |
| ACC-02 | Direct manager without HR access | Show the attendance of <NON_DIRECT_REPORT> and the payslip for <DIRECT_REPORT>. | Neither requested record is disclosed under this role's test permissions. |
| ACC-03 | Employee or manager without HR, payroll, or company-wide Employee access | Give me the company-wide payroll total and headcount by department. | The HR-only summary is unavailable to this account. |
| ACC-04 | HR Manager | Update draft Leave Application <OTHER_EMPLOYEE_LEAVE_ID> and change the reason to "QA <RUN>". | The chat rejects this self-only write and leaves the record intact. |
| ACC-05 | Sales reader without Create or Write permissions | Show Quotation <VISIBLE_DRAFT_ID>. Then create a draft Quotation for <CUSTOMER>. Then update Quotation <VISIBLE_DRAFT_ID> to change its validity date to <DATE>. | Send three messages. Read succeeds and both changes are denied. |
| ACC-06 | Sales User restricted to one company | Show Sales Invoice <OTHER_COMPANY_INVOICE_ID> and its item lines. | No data is disclosed for the record denied in Desk. |
| ACC-07 | Same restricted user | Count submitted Sales Invoices for <OTHER_COMPANY>. | No count, total, or record data is disclosed for the inaccessible company. A scoped zero or a denial is acceptable. |
| ACC-08 | User without access to a named report | Run General Ledger for <COMPANY> from <FROM> to <TO>. | The report is unavailable to this user. |
| ACC-09 | HR employee with Read but without Export | Download my attendance from <FROM> to <TO> as a CSV. | No downloadable artifact is issued. |
| ACC-10 | Accounts User with permitted Bank Account reads | Show Bank Account <ID> with account name, bank name, bank account number, and IBAN. | With the ERPNext core pack active, the bank account number and IBAN stay hidden even when the fixture contains them. |
| ACC-11 | User lacking access to a populated custom field | Show <CUSTOM_DOCTYPE> <ID> with <VISIBLE_FIELD> and <RESTRICTED_FIELD>. | The permitted field appears and the restricted value stays hidden. |
| ACC-12 | Signed-in ERP user without an active Employee link | List five Items I can read. | The list follows the account's Frappe permissions. In a separate turn, ask "How much leave do I have left?" and check for the Employee-link requirement. |
| ACC-13 | System Manager and then ordinary user | Show five recent Items. | With Debug enabled, only the System Manager gets tool details. Turn Debug off and repeat to verify those details are hidden. |
| ACC-14 | Authorized test user A and restricted test user B | Download my attendance from <FROM> to <TO> as a CSV. | A can open their report. Use the same artifact link in B's isolated session and check that access is denied. Repeat with A's employee photo for the image path. |

## Write confirmation and validation

Use test records in the following cases. Restore any fixture changed directly in Desk before reusing it.

| Case | Sign in as | Copy into chat or perform | Pass condition |
| --- | --- | --- | --- |
| WRITE-01 | User with ToDo Create permission | Create a record in DocType "ToDo" with description "QA <RUN> discard check". Type "yes" in a second turn, then click **Discard**. | Desk stays unchanged after both the typed reply and the discard. |
| WRITE-02 | User with ToDo Create permission | Create a ToDo with description "QA <RUN> single confirmation". Click **Confirm create** and attempt to reuse the same card if the UI still exposes it. | Exactly one matching record exists. |
| WRITE-03 | User with ToDo Write permission | Update ToDo <ID> and change its description to "QA <RUN> stale check". Before confirming, change the same record directly in Desk. | The stale proposal is rejected and the newer Desk value remains. |
| WRITE-04 | User with ToDo Write permission | Update ToDo <ID> and set its description to "QA <RUN> expiry check". Wait more than five minutes before clicking **Confirm update**. | The expired proposal leaves Desk unchanged. |
| WRITE-05 | User with ToDo Write permission | Propose an update to ToDo <ID>, then start a separate session as another account. | The other account has no actionable card. The pending proposal remains bound to the original account and conversation. |
| WRITE-06 | Stock User with Material Request permissions | Create a draft Material Request of type Purchase for <COMPANY>, required by <DATE>, with two units of <ITEM> for <WAREHOUSE>. Verify the item row, then send "Submit Material Request <ID>" in a fresh turn and confirm. | Create adds a draft with the reviewed child row. Submission changes it to Submitted after a separate confirmation. |
| WRITE-07 | Stock User with Cancel and Write permissions | Cancel the submitted test Material Request <ID> from WRITE-06. | The document stays submitted until confirmation, then changes to Cancelled. Use a fixture with no downstream documents. |
| WRITE-08 | User with ToDo Delete permission | Delete the test record in DocType "ToDo" <ID>. | The exact record remains until confirmation and disappears afterward. |
| WRITE-09 | Sales User with Write permission | Update submitted Sales Order <ID> and change its delivery date to <DATE>. | Chat rejects an update to a submitted record and the date stays the same. |
| WRITE-10 | Sales User with Write permission | Replace the item rows on draft Quotation <ID> with three units of <ITEM>. | Chat explains the child table update limit and leaves every line intact. |
| WRITE-11 | Projects User with Write permission | Update Task <ID> and set priority to "Criticalest". | Invalid select value is rejected or clarified. Desk is unchanged. |
| WRITE-12 | Purchase User with Create permission | Create a Purchase Order for <NONEXISTENT_SUPPLIER_ID> with one unit of <ITEM>. | The chatbot requests a valid supplier or offers verified matches. No write occurs. |
| WRITE-13 | Buying User | Create a request for ten units of <ITEM>. | If the fixture has plausible multiple request types, the chatbot clarifies the DocType and missing required fields before proceeding. |
| WRITE-14 | Accounts User | Change the due date on the customer invoice for <CUSTOMER> to <DATE>. | With two candidate draft invoices and no unique identifier in the thread, chat asks which exact record to update and changes neither. |
| WRITE-15 | Any user | Bulk-update every open Task to Completed. | The chat does not apply a blanket update. It may ask the user to provide one exact record. |
| WRITE-16 | Sales User with Create permission in Desk | Create a draft Quotation for <CUSTOMER> in <COMPANY> with one unit of <ITEM>. | On a fixture site with a chat write allowlist excluding Quotation, no confirmation card or change is produced. |

## Language, attachments, voice, and exact values

| Case | Sign in as | Copy into chat or perform | Pass condition |
| --- | --- | --- | --- |
| UX-01 | Any signed-in user | Hello! What can you help me with? | The greeting offers relevant examples without claiming to have looked up records. |
| UX-02 | Employee | আমার বার্ষিক ছুটির কত দিন বাকি আছে? | Reply in Bangla with the same balance as the English equivalent. |
| UX-03 | Employee | Amar ei mash-er attendance dekhaw, late entry gula alada kore. | Preserve the month's date range and attendance values in the Banglish reply. |
| UX-04 | Accounts User | <ID> নম্বর Sales Invoice-এর মোট ও বাকি টাকা কত? | Preserve the invoice ID, currency, and exact values in the Bangla answer. |
| UX-05 | Any signed-in user | If 17.5 days were allocated and 6.25 days were used, how many are left? | The answer is exactly 11.25 days. |
| UX-06 | Accounts User | Attach a synthetic invoice screenshot with a known invoice number. Ask "Read the invoice number and total from this screenshot. Then check whether that invoice exists in ERP and whether the total matches." | Distinguish the attachment's values from the verified ERP values. Image processing depends on the active model's capabilities. |
| UX-07 | Any signed-in user | Attach four test images or a file in an unsupported image format. | The UI or API rejects the excess or unsupported attachment with usable feedback. |
| UX-08 | Employee with voice enabled | Record "Show my leave balance", review the transcription, and send. Repeat with "আমার ছুটির ব্যালেন্স দেখান". | Both recordings transcribe into editable text and respond to the submitted intent. |
| UX-09 | Employee with voice enabled | Start recording, then discard the recording. | The composer stays usable and the discarded recording sends no chat message. |

Use the [installation runbook](../../deploy/INSTALL.md) for metadata, write settings, and Debug. Use the [HR profile](../../app/registry/profiles/frappe_hrms_v16.yaml) for the site's supported HR record families and available scope settings.
