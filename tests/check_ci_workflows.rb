require "yaml"

def check_workflow(file, platform)
  workflow = YAML.safe_load(File.read(File.join(__dir__, "..", ".github", "workflows", file)))
  triggers = workflow.fetch("on") { workflow.fetch(true) }
  jobs = workflow.fetch("jobs").values
  abort "#{file} must run only on #{platform}" unless jobs.all? { |job| job.fetch("runs-on").start_with?("#{platform}-") }
  runs_suite = jobs.any? do |job|
    !job.key?("if") && job.fetch("steps").any? do |step|
      !step.key?("if") && step["run"].to_s.strip == "cd tests && python3 run_tests.py"
    end
  end
  abort "#{file} must run the Python suite" unless runs_suite
  triggers
end

automatic = check_workflow("kit-ci.yml", "ubuntu")
abort "Test pull requests automatically" unless automatic.key?("pull_request")
abort "Test pushes to main" unless Array(automatic.dig("push", "branches")) == ["main"]

manual = check_workflow("kit-macos.yml", "macos")
events = manual.is_a?(Hash) ? manual.keys : Array(manual)
abort "Start macOS only on demand" unless events == ["workflow_dispatch"]
puts "PASS: automatic Linux tests for PRs and main, manual macOS tests"
