from make_radar_iq import generate
from make_radar_iq import RadarSpec
import itertools
from scipy.stats import qmc
import numpy as np

# fs_mhz, capture_us, noise_dbm = 100.0, 20_000.0, -90.0
# rng = np.random.default_rng(42)
# u = qmc.Sobol(d=4, scramble=True, seed=42).random(2**13)

# logu = lambda x, lo, hi: lo * (hi/lo) ** x
# pri   = logu(u[:,0], 2, 10_000)                 # µs
# duty  = logu(u[:,1], 0.001, 0.2)
# pw    = np.clip(pri * duty, 0.1, 100)           # µs
# bw    = np.where(u[:,2] < 0.2, 0.0, logu(u[:,2], 0.5, 0.8*fs_mhz))
# bw   *= rng.choice([-1, 1], size=bw.size)       # up/down chirp
# dbm   = noise_dbm + (-10 + 40*u[:,3])           # −10..+30 dB SNR

# ok = (pw < pri) & (capture_us / pri >= 5)
# params = np.column_stack([pri, pw, bw, dbm])[ok][:4096]

# for i, param in enumerate(params[:100]):
#     RadarSpec.pri_us = param[0]
#     RadarSpec.pw_us = param[1]
#     RadarSpec.chirp_mhz = param[2]
#     RadarSpec.pulse_dbm = param[3]
#     #TEST THE PARAM
#     print(str(RadarSpec.pri_us) + ", " + str(RadarSpec.pw_us) + ", " + str(RadarSpec.chirp_mhz) + ", " + str(RadarSpec.pulse_dbm))
#     generate(out_base=f"../../../iqGeneration/test_100/generated_file{i}_PRI{RadarSpec.pri_us}_PW{RadarSpec.pw_us}_Chirp{RadarSpec.chirp_mhz}_Pulse{RadarSpec.pulse_dbm}", spec=RadarSpec)


NUM_SAMPLES = 3
PRI_RATE = [400, 500, 1000] #(out_base=f"../../../iqGeneration/test_100/generated_file{i}_PRI{RadarSpec.pri_us}_PW{RadarSpec.pw_us}_Chirp{RadarSpec.chirp_mhz}_Pulse{RadarSpec.pulse_dbm}", spec=RadarSpec
PULSE_WIDTH = [100, 50, 250]
CHIRP = [-4.243, 4, 10, 20]
PULSE = [-72.84, -10.5, -6, -4, -2, 0, 2, 4, 6, 8, 10, 12, 14]


combinations = list(itertools.product(PRI_RATE, PULSE_WIDTH, CHIRP, PULSE))
print(combinations[:5])
print(len(combinations))

#x%y==0
for i in range(len(combinations[:100])):
    RadarSpec.pri_us = combinations[i][0]
    RadarSpec.pw_us = combinations[i][1]
    RadarSpec.chirp_mhz = combinations[i][2]
    RadarSpec.pulse_dbm = combinations[i][3]

    if RadarSpec.pri_us > RadarSpec.pw_us:
        generate(out_base=f"../../../iqGeneration/test_10/generated_file{i}_PRI{RadarSpec.pri_us}_PW{RadarSpec.pw_us}_Chirp{RadarSpec.chirp_mhz}_Pulse{RadarSpec.pulse_dbm}", spec=RadarSpec)
    else:
        continue

# test code
# RadarSpec.pri_us = 500
# RadarSpec.pw_us = 10
# RadarSpec.chirp_mhz = 2
# RadarSpec.pulse_dbm = -10
# generate(out_base="../../../iqGeneration/test/test_RADAR_iq", spec=RadarSpec)