// contract/carte.ts : la carte de l'argent public. Two kinds of files: `carte.json` (France) and `carte/<dep>.json` (one per département).
// The accounts of each commune are NOT here: the site already reads them in `communes/<dep>.json`.
export type Coord = [lon: number, lat: number] | null            // 4 decimals; null = not published
export type Split = [works: number, supplies: number, services: number, contracts: number] // euros, euros, euros, count
export type Holder = { siren: string; name: string; amount: number; contracts: number; at: Coord; department: string | null; page: boolean } // page = the site has /entreprise/<siren>
export type BuyerKind = "mairie" | "collectivite" | "sante" | "ecole" | "logement" | "etat" | "autre"
export type Buyer = { siret: string; name: string; kind: BuyerKind; commune: string | null; at: Coord; years: Record<string, Split>; top: Holder[] } // top: at most 8, companies only, all years
export type DepartmentFile = { version: 1; department: string; buyers: Buyer[] }
export type DepartmentRow = {
  code: string; name: string
  population: number[]; depenses: number[]; equipement: number[]; dette: number[]   // sums over its communes, aligned with `years`
  contracts: Record<string, Split>; top: Holder[]                                    // buyers located in the département
}
export type NationalYear = { retraites: number; sante: number; solidarite: number; interets: number; defense: number; total: number } // euros, all public bodies
export type CarteFile = {
  version: 1; generatedAt: string
  years: number[]; contractYears: number[]; partialYear: number | null   // partialYear: the contract year still running
  departments: DepartmentRow[]
  medians: Record<string, Record<"depenses" | "equipement" | "dette", number[]>> // by size stratum, euros per inhabitant, aligned with `years`
  strata: Record<string, string>
  national: Record<string, NationalYear>
  excluded: { rule: string; buyers: number; amount: number }[]           // what was left out and why, in French
  sources: { label: string; publisher: string; date: string; licence: string; url: string }[]
  limits: string[]                                                       // short plain French sentences
}
