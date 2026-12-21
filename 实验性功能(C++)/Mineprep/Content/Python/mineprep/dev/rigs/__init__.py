"""Explicit editor-only rebuilds. Each operation saves the requested master in place."""


def build_body(profile='biped'):
    from .body import ensure_body_rig
    return ensure_body_rig(profile, rebuild=True)


def build_locomotor(profile='biped'):
    from .locomotor import ensure_locomotor_rig
    return ensure_locomotor_rig(profile, rebuild=True)


def build_physics():
    from .physics import ensure_physics_rig
    return ensure_physics_rig(rebuild=True)


def build_face():
    from .face import ensure_face_control_rig
    return ensure_face_control_rig(rebuild=True)


def build_face3d():
    from .face3d import ensure_face3d_post_process_abp
    return ensure_face3d_post_process_abp(rebuild=True)


def build_bend():
    from .bend import ensure_bend_post_process_abp
    plain = ensure_bend_post_process_abp(rebuild=True)
    combined = ensure_bend_post_process_abp(with_face3d=True, rebuild=True, rebuild_solvers=False)
    return plain, combined


def build_hair():
    from .hair import ensure_hair_dynamics_abp
    return ensure_hair_dynamics_abp(rebuild=True)


def build_all():
    """Rebuild nine animator rigs and all fixed post-process rigs and blueprints."""
    from ...mob.rig_spec import RIG_PATHS
    for profile in ('biped', 'quadruped'):
        build_body(profile)
    build_physics()
    build_face()
    for profile in RIG_PATHS:
        build_locomotor(profile)
    build_face3d()
    build_bend()
    build_hair()
