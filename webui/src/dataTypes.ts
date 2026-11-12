export interface DataSource {
  id: string;
  label: string;
  provider: string;
  mode: string;
  can_pull: boolean;
  status: string;
  first_date: string | null;
  last_date: string | null;
  rows: number;
  bytes: number;
  file_count: number;
  path: string;
  detail: string;
  known_missing_stock_days?: number;
  documented_nontrading_stock_days?: number;
  field_quality?: DataFieldQuality;
  fields_complete?: boolean;
}
export interface DataInventory {
  root: string;
  as_of: string;
  target_session: string;
  datasets: DataSource[];
  scope: string;
}
export interface DataRange {
  datasets: string[];
  start_date: string;
  end_date: string;
  codes: string[];
}
export interface SourceCheck {
  start_date?: string;
  end_date?: string;
  dataset: string;
  label: string;
  coverage: string;
  ready: boolean | null;
  detail: string;
  rows_in_range?: number;
  missing_dates: string[];
  missing_codes?: string[];
  missing_examples?: { date: string; stock_code: string }[];
  missing_stock_days?: number;
  missing_session_count?: number;
  invalid_daily_rows?: number;
  first_invalid_date?: string | null;
  first_missing_date?: string | null;
  sparse_present_stock_days?: number;
  invalid_grid_stock_days?: number;
  collection_complete?: boolean;
  missing_collection_dates?: string[];
  source_scope?: string;
  field_quality?: DataFieldQuality;
  fields_complete?: boolean;
}
export interface DataCheck {
  start_date: string;
  end_date: string;
  codes: string[];
  trading_days: number;
  checks: SourceCheck[];
  scope: string;
}
export interface DataPlan extends DataRange {
  ranges?: DataRanges;
  repair_windows?: Record<string, DataRepairWindow[]>;
  scope: string;
  warnings: string[];
  check: DataCheck;
}
export interface DataRepairWindow {
  start_date: string;
  end_date: string;
  missing_stock_days?: number;
  missing_stock_count?: number;
  missing_session_count?: number;
  invalid_daily_rows?: number;
  invalid_minute_stock_days?: number;
  invalid_minute_stock_count?: number;
  affected_stock_count?: number;
}
export interface DataGap {
  code: string;
  start?: string;
  end?: string;
  date?: string;
  status?: string;
  error?: string;
  attempts?: { source?: string; status?: string; error?: string }[];
}
export interface DataFieldQuality {
  rows: number;
  complete?: boolean;
  status?: string;
  missing_by_field?: Record<string, number>;
  named_rows?: number;
  ratio_rows?: number;
}
export interface DataJob extends DataRange {
  purpose?: string;
  scheduler?: string;
  max_parallel_sources?: number;
  sources?: Record<
    string,
    {
      status: string;
      phase: string;
      supplier: string;
      active_supplier?: string;
      waiting_for?: string | null;
       completed_units?: number;
       checkpointed_units?: number;
       reused_units?: number;
      total_units?: number | null;
      started_at?: number;
      finished_at?: number;
      updated_at?: number;
      completed_windows?: number;
      processed_windows?: number;
      total_windows?: number;
      window_start?: string;
      window_end?: string;
       unit?: 'shards' | 'page' | 'security';
       shard_granularity?: 'stock_day' | string;
       saved_shards?: number;
       resolved_without_rows?: number;
      total_shards?: number;
      reused_shards?: number;
       merged_shards?: number;
       merge_input_done?: number;
       merge_input_total?: number;
        merge_stage?: 'partitioning' | 'deduplicating';
        merge_year?: number;
        merge_rows_processed?: number;
        merge_rows_total?: number;
        merge_buckets_done?: number;
        merge_buckets_total?: number;
      validated_rows?: number;
      failed_shards?: number;
      crosschecked_shards?: number;
      local_complete_codes?: number;
      elapsed_seconds?: number;
      suppliers?: Record<string, {
        status: string;
        active_shard?: string | null;
        completed_shards: number;
        rows: number;
        seconds: number;
          errors: number;
          error_count_scope?: 'requests_and_quality';
         quality_rejections?: number;
         empty_responses?: number;
         range_unavailable?: number;
         last_outcome?: string;
        last_error?: string;
        cooldown_until?: number;
        requests?: { day?: string; requests?: number; retries?: number; network_errors?: number; rate_limited?: number; used?: number; limit?: number };
      }>;
    }
  >;
  ranges?: DataRanges;
  id: string;
  status: string;
  phase: string;
  created_at: number;
  updated_at: number;
  current_dataset: string | null;
  completed_units?: number;
  total_units?: number;
  completed_windows?: number;
  processed_windows?: number;
  total_windows?: number;
  window_start?: string;
  window_end?: string;
  cancel_requested?: boolean;
  error?: string;
  results: Record<
    string,
    {
      status: string;
      rows_added?: number;
      rows_received?: number;
      rows_after?: number;
      error?: string;
      detail?: string;
      acquisition_complete?: boolean;
      data_complete?: boolean | null;
      field_quality?: DataFieldQuality;
      query_receipt?: {
        complete?: boolean;
        field_quality?: DataFieldQuality;
        cache?: {fresh_queries?: number; reused_queries?: number; oldest_observation?: number | null;
          max_age_seconds?: number};
      };
       check?: SourceCheck;
       failed_shards?: number;
       missing_shards?: DataGap[];
    }
  >;
}
export type DataRanges = Record<
  string,
  { start_date: string; end_date: string }
>;
