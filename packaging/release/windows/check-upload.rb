# Inspect the producing workflow before the first Actions artifact upload.
require "yaml"

file = ARGV.fetch(0, ".github/workflows/package-windows.yml")
jobs = YAML.safe_load_file(file).fetch("jobs")
uploads = jobs.flat_map do |name, job|
  job.fetch("steps", []).filter_map do |step|
    next unless step.fetch("uses", "").start_with?("actions/upload-artifact@")
    [name, step.dig("with", "path")]
  end
end
review_files = "target/candidate-review/manifest.json\ntarget/candidate-review/receipt.json\n"
expected = [["package", review_files], ["package", '${{ steps.select.outputs.paths }}']]
abort "Unexpected artifact upload paths: #{uploads.inspect}" unless uploads == expected
