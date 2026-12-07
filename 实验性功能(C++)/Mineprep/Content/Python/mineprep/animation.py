"""Shared AnimSequence data writing for importers and editor recording."""
import unreal


def write_anim_tracks(anim, reference, animated_tracks, frame_count, *, float_curves=None, save=True):
    """Write local bone transforms and float curves, including the terminal key."""
    nframes = max(1, int(frame_count))
    nkeys = nframes + 1
    ctrl = anim.controller
    dm = unreal.load_object(None, anim.get_editor_property('data_model_interface').get_path_name())
    rate = dm.get_frame_rate()
    if rate.denominator <= 0 or rate.numerator <= 0:
        raise ValueError(f'无效的动画帧率: {rate.numerator}/{rate.denominator}')
    fps = rate.numerator / rate.denominator

    # Pre-validate and prepare all bone tracks and float curves before mutating the sequence.
    prepared_bones = []
    for name, entry in reference.items():
        transforms = animated_tracks.get(name)
        if transforms is None:
            transforms = [entry['local']] * nkeys
        elif len(transforms) != nkeys:
            raise ValueError(f'{name}: 采样键数 {len(transforms)} 与目标帧数 {nkeys} 不一致')
        positions, rotations, scales = [], [], []
        previous = None
        for transform in transforms:
            positions.append(transform.translation)
            q = transform.rotation
            if previous is not None and (previous.x * q.x + previous.y * q.y + previous.z * q.z + previous.w * q.w) < 0:
                q = unreal.Quat(-q.x, -q.y, -q.z, -q.w)
            rotations.append(q)
            scales.append(transform.scale3d)
            previous = q
        prepared_bones.append((name, positions, rotations, scales))

    prepared_curves = []
    for name, samples in (float_curves or {}).items():
        values = list(samples)
        if len(values) == 1 and nkeys == 2:
            values *= 2
        if len(values) != nkeys:
            raise ValueError(f'{name}: 曲线采样键数 {len(values)} 与目标帧数 {nkeys} 不一致')
        keys = [unreal.RichCurveKey(time=i / fps, value=float(v)) for i, v in enumerate(values)]
        prepared_curves.append((name, keys))

    ctrl.open_bracket('Write Mineprep AnimSequence', should_transact=False)
    try:
        ctrl.remove_all_bone_tracks(should_transact=False)
        ctrl.remove_all_curves_of_type(unreal.RawCurveTrackTypes.RCT_FLOAT, should_transact=False)
        if int(dm.get_number_of_frames()) != nframes:
            ctrl.set_number_of_frames(unreal.FrameNumber(nframes), should_transact=False)
        for name, positions, rotations, scales in prepared_bones:
            if not ctrl.add_bone_curve(name, should_transact=False):
                raise RuntimeError(f'添加骨骼轨道失败: {name}')
            if not ctrl.set_bone_track_keys(name, positions, rotations, scales, should_transact=False):
                raise RuntimeError(f'写入骨骼轨道关键帧失败: {name}')
        for name, keys in prepared_curves:
            identifier = unreal.AnimationCurveIdentifierExtensions.set_curve_identifier(
                unreal.AnimationCurveIdentifier(), unreal.Name(name), unreal.RawCurveTrackTypes.RCT_FLOAT,
            )
            if not ctrl.add_curve(identifier, should_transact=False):
                raise RuntimeError(f'添加浮点曲线失败: {name}')
            if not ctrl.set_curve_keys(identifier, keys, should_transact=False):
                raise RuntimeError(f'写入浮点曲线关键帧失败: {name}')
    finally:
        ctrl.close_bracket(should_transact=False)
    if save and not unreal.EditorAssetLibrary.save_loaded_asset(anim, only_if_is_dirty=False):
        raise RuntimeError('保存动画失败: ' + anim.get_path_name())
    return anim
