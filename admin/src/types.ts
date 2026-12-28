export interface AuthUser {
  id: string;
  email: string;
  full_name: string;
  role: string;
  status: string;
}

export interface OverviewData {
  users: {
    total: number;
    active_ai_24h: number;
    active_login_7d: number;
    active_devices: number;
  };
  subscriptions: {
    by_plan: Record<string, number>;
    total_active: number;
  };
  ai: {
    total_requests: number;
    requests_30d: number;
    tokens_consumed_30d: number;
    provider_cost_usd_30d: number;
    enabled_providers: number;
    enabled_models: number;
  };
  revenue: {
    net_total_paise: number;
    net_30d_paise: number;
    currency: string;
  };
  releases: {
    published: number;
  };
}

export interface AdminUserRow {
  id: string;
  email: string;
  full_name: string;
  role: string;
  status: string;
  plan_code: string;
  plan_name: string;
  subscription_balance: number;
  purchased_balance: number;
  created_at: string;
  last_login_at: string | null;
}

export interface ProviderRow {
  id: string;
  slug: string;
  name: string;
  provider_type: string;
  base_url: string;
  has_api_key: boolean;
  api_key_hint: string;
  enabled: boolean;
  priority: number;
  timeout_seconds: number;
}

export interface ModelRow {
  id: string;
  provider_id: string;
  provider_name: string;
  model_id: string;
  upstream_model_id: string;
  display_name: string;
  tier: string;
  input_cost_per_1m_usd: number;
  output_cost_per_1m_usd: number;
  input_token_multiplier: number;
  output_token_multiplier: number;
  enabled: boolean;
  is_default: boolean;
}

export interface ReleaseRow {
  id: string;
  version: string;
  channel: string;
  platform: string;
  arch: string;
  file_name: string;
  download_url: string;
  file_size: number;
  sha256: string;
  authenticode_signed: boolean;
  mandatory: boolean;
  is_published: boolean;
  release_notes: string;
  published_at: string | null;
}

export interface PaymentRow {
  id: string;
  user_email: string;
  kind: string;
  reference_code: string;
  razorpay_order_id: string | null;
  razorpay_payment_id: string | null;
  amount_paise: number;
  refunded_paise: number;
  mode: string;
  status: string;
  tokens_granted: number;
  created_at: string;
}

export interface WebhookRow {
  id: string;
  event_id: string;
  event_type: string;
  signature_valid: boolean;
  status: string;
  error_message: string | null;
  received_at: string;
}

export interface RateLimitRow {
  id: string;
  scope: string;
  requests_per_minute: number;
  tokens_per_minute: number;
  concurrent_requests: number;
  description: string;
}

export interface AuditRow {
  id: string;
  actor_email: string | null;
  actor_role: string | null;
  action: string;
  target_type: string | null;
  target_id: string | null;
  ip_address: string | null;
  after_json: Record<string, unknown> | null;
  created_at: string;
}

export interface UsageRow {
  id: string;
  request_id: string;
  user_email: string;
  model_id: string;
  status: string;
  prompt_tokens: number;
  completion_tokens: number;
  neuro_tokens_charged: number;
  provider_cost_usd: number;
  latency_ms: number;
  error_code: string | null;
  created_at: string;
}

export interface SubscriptionRow {
  id: string;
  user_email: string;
  plan_name: string;
  plan_code: string;
  status: string;
  provider: string;
  current_period_end: string;
}
