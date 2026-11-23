"""Bounded, fail-closed BIOS and persistent boot-order reconciliation."""
import math
import re
import time

from ansible_collections.kosmos.idrac.plugins.module_utils import policy


class LifecycleError(Exception):
    """A safe lifecycle failure, including the last attempted mutation."""

    def __init__(self, message, *, phase, job_id='', reset_requested=False, changed=False):
        super().__init__(message)
        self.phase = phase
        self.job_id = job_id
        self.reset_requested = reset_requested
        self.changed = changed


def _task(task, job_id, complete=False):
    policy.require(isinstance(task, dict) and task.get('Id') == job_id)
    policy.require(task.get('TaskStatus') == 'OK')
    state = task.get('TaskState')
    policy.require(state in {'New', 'Starting', 'Running', 'Pending', 'Suspended', 'Completed'})
    if complete:
        if state == 'Completed':
            policy.require(task.get('PercentComplete') == 100)
            return True
        return False
    policy.require(state != 'Completed')
    return True


def _power(system, reset_type):
    policy.require(reset_type in ('GracefulRestart', 'ForceRestart'))
    policy.require(system.get('PowerState') == 'On')
    actions = system.get('Actions', {})
    reset = actions.get('#ComputerSystem.Reset', {})
    policy.require(reset_type in reset.get('ResetType@Redfish.AllowableValues', []))


def _public_bios(values):
    return {key: ('<unavailable>' if not isinstance(value, str)
                  else '<redacted>' if key == 'HttpDev1Uri' and value else value)
            for key, value in values.items()}


def reconcile(device, *, stage, desired, apply=False, check_mode=False,
              allow_reboot=False, reset_type='GracefulRestart', http_boot=False,
              existing_job_id='', requeue_job_id='', allow_diskless=False,
              readiness_timeout=120, job_timeout=1800, poll_interval=5):
    """Reconcile one owned policy using fresh observations and exact job identity."""
    phase = 'inspect'
    job_id = ''
    reviewed_diff = None
    changed = False
    reset_requested = False

    def observe():
        state = device.observe()
        if stage == 'order':
            policy.reviewed_order(desired, state['system'], state['options'],
                                  state['sources'], device.nic, allow_diskless)
        return state

    def difference(state):
        if stage == 'bios':
            attrs = state['bios']['Attributes']
            return policy.settings_diff(attrs, desired)
        return state['system']['Boot']['BootOrder'] != desired

    def result(state, did_change):
        if stage == 'bios':
            current = {key: state['bios']['Attributes'][key] for key in desired}
            current = _public_bios(current)
            public_desired = _public_bios(desired)
        else:
            current = list(state['system']['Boot']['BootOrder'])
            public_desired = list(desired)
        return {'changed': did_change,
                'converged': policy.settings_converged(state, desired, stage),
                'current': current, 'desired': public_desired, 'diff': reviewed_diff,
                'job_id': job_id, 'reset_requested': reset_requested}

    def poll(predicate, timeout):
        deadline = time.monotonic() + timeout
        while True:
            if predicate():
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise policy.PolicyError('Timed out waiting for iDRAC lifecycle state')
            time.sleep(min(poll_interval, remaining))

    try:
        policy.require(stage in ('bios', 'order'))
        policy.require(all(isinstance(v, bool) for v in
                           (apply, check_mode, allow_reboot, http_boot, allow_diskless)))
        policy.require(all(isinstance(v, (int, float)) and not isinstance(v, bool)
                           and math.isfinite(v) and v > 0
                           for v in (readiness_timeout, job_timeout, poll_interval)))
        policy.require(all(isinstance(jid, str) and (not jid or re.fullmatch(r'JID_[0-9]+', jid))
                           for jid in (existing_job_id, requeue_job_id)))
        policy.require(not (existing_job_id and requeue_job_id))
        policy.require(stage == 'bios' or not requeue_job_id)
        job_id = existing_job_id or requeue_job_id

        writing = apply and not check_mode
        phase = 'preflight' if writing else 'inspect'
        state = observe()
        delta = difference(state)
        if stage == 'bios':
            reviewed_diff = _public_bios(delta)
        else:
            reviewed_diff = {'before': state['system']['Boot']['BootOrder'], 'after': desired} if delta else {}
        if not writing:
            return result(state, bool(apply and check_mode and delta))
        claim = existing_job_id or requeue_job_id
        policy.settings_guard(state, desired, stage, claim)
        if not delta:
            policy.require(not claim)
            return result(state, False)
        policy.require(allow_reboot)
        _power(state['system'], reset_type)
        policy.settings_override(state['system'], http_boot)
        if stage == 'bios' and not existing_job_id:
            phase = 'bios_registry'
            policy.bios_stage_attributes(delta, state['bios'], device.bios_registry(state['bios']))

        if requeue_job_id:
            phase = 'requeue'
            policy.settings_requeue(state, desired, requeue_job_id, device.get_task(requeue_job_id))
            pending = dict(state['pending_bios'])
            job_id = requeue_job_id
            changed = True
            device.delete_job(job_id)
            poll(lambda: device.get_job(job_id, missing_ok=True) is None, readiness_timeout)
            state = observe()
            policy.settings_requeue_pending(state, desired, pending)
            delta = difference(state)
            policy.bios_stage_attributes(delta, state['bios'], device.bios_registry(state['bios']))
            _power(state['system'], reset_type)
            policy.settings_override(state['system'], http_boot)

        if http_boot:
            phase = 'arm_http'
            # A transport failure may occur after the request reached the controller.
            previously_changed = changed
            changed = True
            armed_changed = device.arm_http()
            changed = previously_changed or armed_changed
            state = observe()
            policy.settings_override(state['system'], True, armed=True)
            if requeue_job_id:
                policy.settings_requeue_pending(state, desired, pending)
            else:
                policy.settings_guard(state, desired, stage, existing_job_id)
            previous_delta = delta
            delta = difference(state)
            policy.require(delta == previous_delta)
            policy.require(bool(delta))
            _power(state['system'], reset_type)

        binding = None
        if existing_job_id:
            job_id = existing_job_id
        else:
            previous_ids = [job['Id'] for job in state['jobs']]
            phase = 'stage'
            changed = True
            if stage == 'bios':
                returned_id = device.stage_bios(delta)
                policy.require(isinstance(returned_id, str) and re.fullmatch(r'JID_[0-9]+', returned_id))
                policy.require(returned_id not in previous_ids)
                job_id = returned_id
                binding = {'job_id': job_id, 'attributes': dict(delta),
                           'previous_job_ids': previous_ids}
            else:
                returned_id = device.stage_order(desired) or ''
                policy.require(isinstance(returned_id, str))
                if returned_id:
                    policy.require(re.fullmatch(r'JID_[0-9]+', returned_id))
                    policy.require(returned_id not in previous_ids)
                    job_id = returned_id
                phase = 'discover'
                found = {'state': None, 'id': ''}

                def discover():
                    fresh = observe()
                    candidate = policy.new_settings_job(fresh['jobs'], previous_ids, returned_id)
                    if candidate:
                        policy.settings_guard(fresh, desired, stage, candidate)
                        found.update(state=fresh, id=candidate)
                        return True
                    if not returned_id and policy.settings_converged(fresh, desired, stage):
                        found.update(state=fresh, id='')
                        return True
                    return False

                poll(discover, readiness_timeout)
                state, job_id = found['state'], found['id']
                if not job_id:
                    return result(state, changed)

        def job_reached(target):
            job = device.get_job(job_id, missing_ok=True) if target == 'ready' else device.get_job(job_id)
            if job is None:
                return False
            reached = policy.settings_job(job, job_id, target, binding)
            if job.get('JobState') == 'Completed':
                policy.require(target == 'complete' and reached)
            return reached

        phase = 'readiness'
        poll(lambda: job_reached('ready'), readiness_timeout)
        _task(device.get_task(job_id), job_id)
        phase = 'pre_reset'
        state = observe()
        policy.settings_guard(state, desired, stage, job_id, binding)
        policy.require(policy.settings_job(device.get_job(job_id), job_id, 'ready', binding))
        _task(device.get_task(job_id), job_id)
        system = device.read_system()
        policy.settings_override(system, http_boot, armed=http_boot)
        _power(system, reset_type)
        phase = 'reset'
        reset_requested = True
        changed = True
        device.reset(reset_type)
        phase = 'completion'
        poll(lambda: job_reached('complete'), job_timeout)
        poll(lambda: _task(device.get_task(job_id), job_id, complete=True), readiness_timeout)
        phase = 'convergence'
        state = observe()
        policy.require(policy.settings_converged(state, desired, stage))
        return result(state, changed)
    except LifecycleError:
        raise
    except Exception:
        # Do not relay controller bodies, exception text, or arbitrary values.
        raise LifecycleError('iDRAC settings reconciliation failed', phase=phase,
                             job_id=job_id, reset_requested=reset_requested,
                             changed=changed) from None
