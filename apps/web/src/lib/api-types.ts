import type { components } from "./types.generated";

type S = components["schemas"];
export type UserPublic = S["UserPublic"];
export type TokenResponse = S["TokenResponse"];
export type ProviderStatus = S["ProviderStatus"];
export type FreshnessStatus = S["FreshnessStatus"];
export type RegisterRequest = S["RegisterRequest"];
export type LoginRequest = S["LoginRequest"];
export type AnalyzeResponse = S["AnalyzeResponse"];
export type PredictionResponse = S["PredictionResponse"];
export type EvidencePack = S["PredictionEvidencePack"];
export type SignalDriver = S["SignalDriver"];
export type HistoricalAccuracyRef = S["HistoricalAccuracyRef"];
export type InstrumentOut = S["InstrumentOut"];
export type FixtureOut = S["FixtureOut"];
export type PredictionListItem = S["PredictionListItem"];
export type AIExplanation = S["AIExplanation"];
export type Candle = S["Candle"];
