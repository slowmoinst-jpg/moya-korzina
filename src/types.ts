export type UnitType = 'pcs' | 'kg';

export interface Product {
  id: number;
  name: string;
  brand: string | null;
  weight_g: number | null;
  unit: UnitType;
  category: string | null;
  active: boolean;
  title?: string | null;
  photo?: string | null;
  previouslyBought?: boolean;
}

export interface Store {
  id: number;
  code: string;
  name: string;
  delivery_fee: number;
  free_delivery_from: number;
  min_order: number;
  connector_type: string;
}

export interface Card {
  id: number;
  bank: string;
  name: string;
}

export interface Offer {
  id: number;
  card_id: number;
  store_id: number;
  percent: number;
  cap_rub: number;
  min_check_rub: number;
  valid_from: string | null;
  valid_to: string | null;
  requires_activation: boolean;
  activated: boolean;
  cap_used: number;
}

export interface StoreProductPrice {
  store_code: string;
  sku: string;
  raw_name: string;
  price: number;
  unit: UnitType | null;
  weight_g: number | null;
  price_per_kg: number | null;
  in_stock: boolean;
  fetched_at: string;
  expires_at_ms?: number | null;
  source: 'live' | 'fallback';
  from_cart?: boolean;
}

export interface Basket {
  id: number;
  name: string;
  created_at: string;
  source: 'manual' | 'average' | 'history';
}

export interface BasketItem {
  basket_id: number;
  product_id: number;
  qty: number;
  preferred_store?: string | null;
  fallback_product_id?: number | null;
}

export interface BasketLine {
  product_id: number;
  expected_products?: Record<string, { id: number; name: string; sku: string }>;
  name: string;
  title: string;
  unit: UnitType;
  qty: number;
  prices: Record<string, number>;
  in_stock: Record<string, boolean>;
  notes: Record<string, string | null>;
  adjust: Record<string, number>;
}

export interface VariantLine {
  /** product_id остаётся ключом исходной строки, даже при замене в одной сети. */
  expected_product_id?: number;
  expected_sku?: string;
  store_code: string;
  store_name: string;
  card_id: number | null;
  card_name: string | null;
  product_id: number;
  product_name: string;
  qty: number;
  unit: UnitType;
  price: number;
  discount: number;
  note: string | null;
}

export interface StoreBreakdown {
  store_code: string;
  store_name: string;
  subtotal: number;
  delivery: number;
  service_fee: number;
  promo_discount: number;
  promo_label: string | null;
  bonus_applied: number;
  bonus_available: number;
  discount: number;
  total: number;
  card_id: number | null;
  card_name: string | null;
  offer_id: number | null;
  lines: VariantLine[];
  below_min_order: boolean;
  min_order_effective?: number;
  free_delivery_from_effective?: number;
  address_checked: string | null;
  live_verified: boolean;
  /** Итог сети до будущего кэшбэка, когда прочитан и проверен. */
  network_total?: number | null;
  /** Промежуточный итог с витрины, включая сборы и без доставки. */
  cart_subtotal?: number | null;
  /** Сеть может вернуть итог, не раскрыв стоимость доставки. */
  delivery_known?: boolean;
}

export interface Variant {
  stores: StoreBreakdown[];
  total: number;
  baseline: number;
  penalty: number;
  handover: number;
  pack_extra: number;
  missing_products: string[];
  savings_rub: number;
  savings_pct: number;
  title: string;
  effort_total: number;
}

export interface PurchaseRow {
  id: number;
  date: string;
  store_id: number;
  store_code: string;
  store_name: string;
  product_id: number | null;
  raw_name: string;
  qty: number;
  unit_price: number;
  total: number;
  receipt_key: string;
  is_service?: boolean;
  recommendable?: boolean;
}

export interface ReceiptRecord {
  key: string;
  date: string;
  store: string;
  total: number;
  rows: number;
  source: string;
}

export interface StoreConnection {
  store_code: string;
  connected: boolean;
  connectedAt?: string | null;
  disconnectSeen?: string | null;
  again: boolean;
  last: string | null;
  mode?: 'session' | 'manual';
}

export interface StorePerk {
  store_code: string;
  promo_label: string | null;
  promo_percent: number;
  promo_rub: number;
  bonus_balance: number;
  bonus_max_pct: number;
}

export type StoreQuoteReason =
  | 'login'
  | 'address'
  | 'refused'
  | 'empty'
  | 'cant'
  | 'failed'
  | 'lost';

export interface StoreCartQuote {
  store_code: string;
  status: 'idle' | 'collecting' | 'ready' | 'error';
  reason?: StoreQuoteReason | null;
  basket_id?: number | null;
  stamp: string | null;
  updated_at: string | null;
  expires_at_ms?: number | null;
  address: string | null;
  available_count: number;
  total_count: number;
  missing_names: string[];
  goods_total: number | null;
  cart_subtotal?: number | null;
  delivery_fee: number | null;
  service_fee: number;
  min_order?: number | null;
  free_delivery_from?: number | null;
  promo_discount: number;
  promo_label: string | null;
  bonus_balance: number;
  bonus_max_use: number;
  store_total: number | null;
  /** Сервер проверил свежесть, полноту и отсутствие лишних товаров в денежной смете. */
  totals_usable?: boolean;
  /** Сервер подтвердил свежий полный состав без лишних товаров. */
  items_confirmed?: boolean;
  /** В свежем отчёте магазина есть товары сверх списка. */
  has_extra_items?: boolean;
  source?: 'network' | 'ours' | null;
  note: string | null;
  cart_link?: string | null;
}

export interface Workspace {
  phone: string;
  address: string | null;
  point: [number, number] | null;
  products: Map<number, Product>;
  nextProductId: number;
  /** product_id -> store_code -> StoreProductPrice */
  prices: Map<number, Map<string, StoreProductPrice>>;
  cards: Card[];
  offers: Offer[];
  baskets: Basket[];
  nextBasketId: number;
  /** basket_id -> BasketItem[] */
  basketItems: Map<number, BasketItem[]>;
  history: PurchaseRow[];
  receipts: ReceiptRecord[];
  connections: Map<string, StoreConnection>;
  storeQuotes: Map<string, StoreCartQuote>;
  storePerks: Map<string, StorePerk>;
  applyBonuses: boolean;
  lastBasketId: number | null;
  repeated: { key: string; basket: number } | null;
  fnsConnected: boolean;
  fnsPhone: string | null;
  fnsSyncedAt: string | null;
}

export interface ScreenMeta {
  key: string;
  path: string;
  title: string;
  eyebrow: string;
  section: string;
}
