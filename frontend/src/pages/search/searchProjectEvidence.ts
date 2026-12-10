export type SearchProjectTab = 'detail' | 'evidence'

export type SearchProjectSelection = {
  projectId: string
  personId: string
  evidenceIds: string[]
  initialTab: SearchProjectTab
}

export function createSearchProjectSelection(
  personId: string,
  projectId: string,
  evidenceIds: readonly string[] | null | undefined,
  initialTab: SearchProjectTab,
): SearchProjectSelection {
  return { personId, projectId, evidenceIds: [...new Set((evidenceIds ?? []).filter(Boolean))], initialTab }
}

/** Keep exactly the search-linked evidence in the original search order. */
export function selectSearchProjectEvidence<T extends { id: string }>(
  evidenceIds: readonly string[],
  rows: readonly T[],
): { items: T[]; missingCount: number } {
  const byId = new Map<string, T>()
  for (const row of rows) {
    if (!byId.has(row.id)) byId.set(row.id, row)
  }
  const ids = [...new Set(evidenceIds.filter(Boolean))]
  const items: T[] = []
  let missingCount = 0
  for (const id of ids) {
    const row = byId.get(id)
    if (row) items.push(row)
    else missingCount++
  }
  return { items, missingCount }
}

export function matchesSelectedProject(
  selection: SearchProjectSelection,
  project: { id: string; person_id: string } | null | undefined,
): boolean {
  return Boolean(project && project.id === selection.projectId && project.person_id === selection.personId)
}
