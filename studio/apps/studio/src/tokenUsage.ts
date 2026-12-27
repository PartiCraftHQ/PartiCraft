export interface TokenUsageSeries {
  model: string | null;
  provider?: string;
  // Null means no recorded token count for this bucket.
  estimatedInputs?: (number | null)[];
  totals: (number | null)[];
}

export interface TokenUsageAPI {
  series(boundaries: number[]): Promise<TokenUsageSeries[] | null>;
}
