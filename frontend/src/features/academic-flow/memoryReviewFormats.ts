export const memoryReviewFormats = new Set(["xlsx", "xls", "doc", "docx", "pdf", "txt", "md", "markdown", "csv", "tsv", "pptx"]);
export function supportsMemoryReview(name = "") {
  return memoryReviewFormats.has(name.trim().toLowerCase().replace(/^.*[.]/, ""));
}
