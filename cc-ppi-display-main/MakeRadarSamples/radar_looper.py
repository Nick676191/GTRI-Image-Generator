from make_radar_iq import generate
from make_radar_iq import RadarSpec
import itertools


NUM_SAMPLES = 3
PRI_RATE = [200, 500, 1000]
PULSE_WIDTH = [10, 50, 250]
CHIRP = [2, 4, 10, 20]
PULSE = [-10, -8, -6, -4, -2, 0, 2, 4, 6, 8, 10, 12, 14]


combinations = list(itertools.product(PRI_RATE, PULSE_WIDTH, CHIRP, PULSE))
print(combinations[:5])
print(len(combinations))


# for i in range(len(combinations[:100])):
#     RadarSpec.pri_us = combinations[i][0]
#     RadarSpec.pw_us = combinations[i][1]
#     RadarSpec.chirp_mhz = combinations[i][2]
#     RadarSpec.pulse_dbm = combinations[i][3]

#     if RadarSpec.pri_us > RadarSpec.pw_us:
#         generate(out_base=f"../../../iqGeneration/script_files_again/generated_file{i}_PRI{RadarSpec.pri_us}_PW{RadarSpec.pw_us}_Chirp{RadarSpec.chirp_mhz}_Pulse{RadarSpec.pulse_dbm}", spec=RadarSpec)
#     else:
#         continue

# test code
RadarSpec.pri_us = 1000
RadarSpec.pw_us = 20
RadarSpec.chirp_mhz = 10
RadarSpec.pulse_dbm = -10
generate(out_base="../../../iqGeneration/test/test_RADAR_iq", spec=RadarSpec)