export function filingIndexUrl(
  cik: string | null | undefined,
  accession: string | null | undefined,
): string | null {
  if (!cik || !accession) return null
  const digits = cik.replace(/\D/g, "")
  const folder = accession.replace(/-/g, "")
  if (!digits || !folder) return null
  return `https://www.sec.gov/Archives/edgar/data/${Number(digits)}/${folder}/`
}
