# Add one release destination

Run setup from the Agent clone of the release source. Preview one additional project or host against each project's main branch before preparing changes. Reuse Kit's clone layout and normal PR workflow. Avoid copying release settings by hand or configuring the same list in several guides.

Prepare one isolated policy change per affected project. Reruns must leave existing work intact. Check roles, pin, reviewer configuration and registered keys before editing. An administrator still registers machines and controls the updater. Project Owners still approve every policy change. Never infer release permission from setup.

Exercise five projects, a sixth, a new computer, interrupted preparation, repeated runs and conflicting settings using local Git fixtures.
