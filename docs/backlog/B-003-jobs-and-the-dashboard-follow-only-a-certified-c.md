# Jobs and the dashboard follow only a certified commit's kit pin

status: done
done: 2026-12-18
added: 2026-12-17

Today every job but the sweep follows the kit.lock pin on main's tip. A commit that bypassed the gate can pin its own matching kit.pyz/kit.lock pair until the sweep reverts it. Follow the pin from the newest main commit with a pass certificate or an owner override instead (found in the #38 review).
