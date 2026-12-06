-- Export the current-filing facts FundQA-Auto is generated from (run in Supabase, save result as facts.json)
select json_agg(json_build_object('id',f.id,'class_id',f.class_id,'tag',f.tag,'value',f.value,'dcml',f.dcml,
  'period',f.period,'pm',f.dims->>'PerformanceMeasure','ticker',sc.ticker,'class_name',sc.name,'class_type',sc.class_type,
  'is_main',sc.is_main,'fund',fu.name,'family',fu.family,'fund_type',fu.fund_type,'series_id',sc.series_id,
  'acc',fi.accession_number,'filed',fi.filed_at::text) order by f.id)
from facts f join filings fi on fi.id=f.filing_id join share_classes sc on sc.class_id=f.class_id join funds fu on fu.series_id=sc.series_id
where fi.is_current and f.tag in ('ExpensesOverAssets','NetExpensesOverAssets','ManagementFeesOverAssets',
  'DistributionAndService12b1FeesOverAssets','OtherExpensesOverAssets','FeeWaiverOrReimbursementOverAssets',
  'MaximumSalesChargeImposedOnPurchasesOverOfferingPrice','MaximumDeferredSalesChargeOverOfferingPrice',
  'ExpenseExampleYear01','ExpenseExampleYear03','ExpenseExampleYear05','ExpenseExampleYear10','AvgAnnlRtrPct');
