"""Experimental WDS common-grid adapter, uniform range geometry only.

Uses the standalone Py-ART decoder provided by the caller. Not a production
reader. Mixed range geometries, legacy message 1 and TDWR are rejected.
Behavior reference: Py-ART 2.3.0 nexrad_archive.py (ARM-DOE/pyart).
"""
import hashlib
import numpy as np

FIELDS = {'REF':'reflectivity','VEL':'velocity','SW':'spectrum_width',
          'ZDR':'differential_reflectivity','PHI':'differential_phase',
          'RHO':'cross_correlation_ratio','CFP':'clutter_filter_power_removed'}


def digest(a, dtype):
    return hashlib.sha256(np.asarray(a, dtype=dtype).tobytes()).hexdigest()


def describe_field(a):
    a = np.ma.asarray(a)
    return {'shape':list(a.shape),'valid':int(a.count()),
            'values_hash':digest(a.filled(0), '<f4'),
            'mask_hash':digest(np.ma.getmaskarray(a), 'uint8')}


def describe_metadata(meta, ranges, units):
    return {'shape':{'rays':int(len(meta['time'])), 'gates':int(len(ranges)),
                     'sweeps':int(len(meta['fixed_angle']))},
            'range':{'first_m':float(ranges[0]),'last_m':float(ranges[-1]),
                     'spacing_m':np.unique(np.diff(ranges)).tolist(),
                     'sha256':digest(ranges,'<f8')},
            'time_units':units,
            'metadata_hashes':{k:digest(v,'<f8') for k,v in meta.items()}}


def inspect_grid(nfile):
    if nfile._msg_type != '31':
        raise ValueError('Only message 31 supported by this probe')
    expected_scans = int(nfile.nscans)
    info = nfile.scan_info()
    if len(info) != expected_scans or not info:
        raise ValueError('Incomplete sweep metadata')
    geometry = []
    for i, scan in enumerate(info):
        for m, n, start, step in zip(scan['moments'], scan['ngates'], scan['first_gate'], scan['gate_spacing'], strict=True):
            geometry.append({'scan':i,'moment':m,'gates':int(n), 'first_m':int(start), 'spacing_m':int(step)})
    if not geometry or any(g['gates'] <= 0 or g['spacing_m'] <= 0 for g in geometry):
        raise ValueError('Invalid range geometry')
    unknown = {g['moment'] for g in geometry} - FIELDS.keys()
    if unknown:
        raise ValueError(f'Unmapped moments: {sorted(unknown)}')
    return info, geometry


def adapter_summary(nfile, info, geometry):
    if len({(g['first_m'],g['spacing_m']) for g in geometry}) != 1:
        raise ValueError('Mixed range geometry: interpolation not implemented in this probe')
    start, step = geometry[0]['first_m'], geometry[0]['spacing_m']
    # Match the existing reader's range endpoint convention, including its
    # use of the first moment gate count per scan. This is a parity probe.
    end = max(start + step * (int(s['ngates'][0]) - 0.5) for s in info)
    ranges = np.arange(start, end, step, dtype='float32')
    if len(ranges) < 2 or len(ranges) > 7000 or any(g['gates'] > len(ranges) for g in geometry):
        raise ValueError('Unsupported common range grid')
    counts = [int(s['nrays']) for s in info]
    if any(n <= 0 or n*len(ranges) > 12_000_000 for n in counts):
        raise ValueError('Unsupported sweep size')
    end_idx = np.cumsum(counts, dtype='int32')-1
    start_idx = np.cumsum([0]+counts[:-1], dtype='int32')
    t0, times = nfile.get_times()
    fixed = np.array([x-360.0 if x>180 else x for x in nfile.get_target_angles()], dtype='float32')
    meta = {'time':times,'azimuth':nfile.get_azimuth_angles(),
            'elevation':nfile.get_elevation_angles().astype('float32'),
            'fixed_angle':fixed,'sweep_start_ray_index':start_idx,
            'sweep_end_ray_index':end_idx}
    if len(fixed)!=len(counts) or any(len(meta[k])!=sum(counts) for k in ('time','azimuth','elevation')):
        raise ValueError('Ray metadata length mismatch')
    result = describe_metadata(meta, ranges, 'seconds since '+t0.strftime('%Y-%m-%dT%H:%M:%SZ'))
    result['altitude_m'] = float(nfile.location()[2])
    result['fields'] = {}
    for m in sorted({g['moment'] for g in geometry}):
        a = nfile.get_data(m,len(ranges))
        if a.shape != (sum(counts),len(ranges)):
            raise ValueError(f'Unexpected field shape: {m}')
        result['fields'][FIELDS[m]] = describe_field(a)
        del a
    return result
