# Quiz Time V2 — Real SIQ Corpus Audit

Corpus: `C:\Users\2006k\Downloads\qt2-corpus` | packs: 194 | imported: 183 | questions: 22580 | ffmpeg: True

## Pack counts by SIQ version

| version | packs |
|---|---|
| 4 | 115 |
| 5 | 68 |

## Question status counts

| status | count | % of total |
|---|---|---|
| playable | 20338 | 90.1% (denominator 22580) |
| unsupported | 2028 | 9.0% (denominator 22580) |
| invalid | 214 | 0.9% (denominator 22580) |

## Primary reason frequency

| reason | count |
|---|---|
| `unsupported_mechanic` | 1798 |
| `answer_kind_not_playable` | 191 |
| `invalid_question` | 138 |
| `empty_answer` | 76 |
| `unsupported_answer_kind` | 27 |
| `unsupported_media_kind` | 7 |
| `unsupported_qtype` | 4 |
| `window_exceeded` | 1 |

## Loss by pipeline stage

| stage | count |
|---|---|
| structural | 2241 |
| timeline | 1 |

## Media kinds / mechanisms / answer kinds

- media: `{'image': 12509, 'text': 22580, 'audio': 3580, 'video': 1121, 'html': 8}`
- mechanisms: `{'simple': 20560, 'cat': 517, 'auction': 393, 'secret': 254, 'sponsored': 221, 'bagcat': 217, 'answer_type:select': 200, 'stake': 71, 'norisk': 50, 'forall': 38, 'answer_type:point': 27, 'secretpublicprice': 14, 'stakeall': 14, 'игры': 1, 'аниме': 1}`
- answer kinds: `{'aliases': 22380, 'choice': 200}`

## Pack detail

| file | ver | q | import | prepare | admission |
|---|---|---|---|---|---|
| fp_10052.siq | 4 | 89 | ok | not_tested | partial {'playable': 75, 'unsupported': 14} |
| fp_10189.siq | 4 | 97 | ok | not_tested | playable {'playable': 97} |
| fp_10508.siq | 4 | 132 | ok | not_tested | partial {'playable': 121, 'unsupported': 11} |
| fp_10640.siq | 4 | 99 | ok | not_tested | partial {'unsupported': 34, 'playable': 58, 'invalid': 7} |
| fp_10676.siq | 4 | 207 | ok | not_tested | partial {'playable': 177, 'unsupported': 30} |
| fp_10677.siq | 4 | 185 | ok | not_tested | partial {'playable': 180, 'unsupported': 5} |
| fp_10865.siq | 4 | 97 | ok | not_tested | partial {'playable': 84, 'unsupported': 12, 'invalid': 1} |
| fp_10973.siq | 4 | 181 | ok | not_tested | partial {'playable': 168, 'unsupported': 6, 'invalid': 7} |
| fp_11063.siq | 4 | 87 | ok | not_tested | partial {'playable': 67, 'unsupported': 18, 'invalid': 2} |
| fp_11135.siq | 4 | 27 | ok | not_tested | blocked {'unsupported': 27} |
| fp_11213.siq | 4 | 147 | ok | not_tested | partial {'playable': 113, 'unsupported': 34} |
| fp_11408.siq | 4 | 152 | ok | not_tested | partial {'invalid': 2, 'playable': 137, 'unsupported': 13} |
| fp_11464.siq | 4 | 86 | ok | not_tested | partial {'playable': 83, 'invalid': 3} |
| fp_11465.siq | 4 | 71 | ok | not_tested | partial {'playable': 70, 'invalid': 1} |
| fp_11762.siq | 4 | 0 | import_error:SiqV2ImportError:('duplicate_entry', '') | not_tested |  {} |
| fp_11821.siq | 4 | 91 | ok | not_tested | partial {'playable': 84, 'unsupported': 7} |
| fp_11824.siq | 4 | 90 | ok | not_tested | playable {'playable': 90} |
| fp_11826.siq | 4 | 90 | ok | not_tested | partial {'playable': 84, 'unsupported': 6} |
| fp_11828.siq | 4 | 175 | ok | not_tested | partial {'playable': 152, 'unsupported': 23} |
| fp_11951.siq | 4 | 0 | import_error:SiqV2ImportError:('duplicate_entry', '') | not_tested |  {} |
| fp_12153.siq | 4 | 144 | ok | not_tested | partial {'playable': 129, 'unsupported': 14, 'invalid': 1} |
| fp_12308.siq | 4 | 95 | ok | not_tested | partial {'playable': 91, 'unsupported': 2, 'invalid': 2} |
| fp_12669.siq | 4 | 350 | ok | not_tested | partial {'playable': 307, 'unsupported': 43} |
| fp_12775.siq | 4 | 136 | ok | not_tested | playable {'playable': 136} |
| fp_12783.siq | 4 | 366 | ok | not_tested | partial {'playable': 320, 'unsupported': 45, 'invalid': 1} |
| fp_12834.siq | 4 | 369 | ok | not_tested | partial {'playable': 326, 'unsupported': 43} |
| fp_12846.siq | 4 | 186 | ok | not_tested | partial {'playable': 184, 'unsupported': 1, 'invalid': 1} |
| fp_12876.siq | 4 | 97 | ok | not_tested | partial {'playable': 74, 'unsupported': 23} |
| fp_12914.siq | 4 | 103 | ok | not_tested | partial {'playable': 73, 'unsupported': 30} |
| fp_12922.siq | 4 | 0 | import_error:SiqV2ImportError:('duplicate_entry', '') | not_tested |  {} |
| fp_12924.siq | 4 | 82 | ok | not_tested | partial {'playable': 71, 'unsupported': 10, 'invalid': 1} |
| fp_13003.siq | 4 | 180 | ok | not_tested | partial {'playable': 165, 'unsupported': 15} |
| fp_13181.siq | 4 | 67 | ok | not_tested | partial {'playable': 52, 'unsupported': 12, 'invalid': 3} |
| fp_13280.siq | 4 | 97 | ok | not_tested | partial {'playable': 77, 'unsupported': 19, 'invalid': 1} |
| fp_13329.siq | 4 | 341 | ok | not_tested | partial {'playable': 285, 'unsupported': 56} |
| fp_13351.siq | 4 | 192 | ok | not_tested | partial {'playable': 179, 'unsupported': 10, 'invalid': 3} |
| fp_13358.siq | 4 | 199 | ok | not_tested | partial {'playable': 185, 'invalid': 3, 'unsupported': 11} |
| fp_13363.siq | 4 | 194 | ok | not_tested | partial {'playable': 178, 'unsupported': 16} |
| fp_13364.siq | 4 | 170 | ok | not_tested | partial {'unsupported': 7, 'playable': 163} |
| fp_13388.siq | 4 | 201 | ok | not_tested | partial {'playable': 191, 'invalid': 2, 'unsupported': 8} |
| fp_13416.siq | 4 | 203 | ok | not_tested | partial {'playable': 198, 'unsupported': 5} |
| fp_27258.siq | None | 0 | no_version | not_tested |  {} |
| fp_27260.siq | None | 0 | no_version | not_tested |  {} |
| fp_27261.siq | 5 | 90 | ok | not_tested | partial {'playable': 88, 'unsupported': 2} |
| fp_27326.siq | None | 0 | no_version | not_tested |  {} |
| fp_27327.siq | None | 0 | no_version | not_tested |  {} |
| fp_27350.siq | 5 | 90 | ok | not_tested | partial {'playable': 80, 'unsupported': 10} |
| fp_27358.siq | 5 | 95 | ok | not_tested | partial {'playable': 93, 'unsupported': 2} |
| fp_3328.siq | 4 | 105 | ok | not_tested | partial {'playable': 87, 'unsupported': 18} |
| fp_3330.siq | 4 | 108 | ok | not_tested | partial {'playable': 93, 'unsupported': 15} |
| fp_3334.siq | 4 | 108 | ok | not_tested | partial {'playable': 97, 'unsupported': 11} |
| fp_3360.siq | 4 | 109 | ok | not_tested | partial {'playable': 92, 'unsupported': 17} |
| fp_3393.siq | 4 | 54 | ok | not_tested | partial {'playable': 39, 'unsupported': 15} |
| fp_3666.siq | 4 | 111 | ok | not_tested | partial {'playable': 93, 'unsupported': 17, 'invalid': 1} |
| fp_3751.siq | 4 | 75 | ok | not_tested | playable {'playable': 75} |
| fp_3757.siq | 4 | 75 | ok | not_tested | playable {'playable': 75} |
| fp_4150.siq | 4 | 69 | ok | not_tested | partial {'playable': 64, 'invalid': 2, 'unsupported': 3} |
| fp_4640.siq | 3 | 0 | unsupported_version | not_tested |  {} |
| fp_4673.siq | 4 | 60 | ok | not_tested | partial {'playable': 56, 'unsupported': 4} |
| fp_4688.siq | 4 | 91 | ok | not_tested | partial {'playable': 87, 'unsupported': 2, 'invalid': 2} |
| fp_5002.siq | 4 | 195 | ok | not_tested | partial {'playable': 169, 'unsupported': 26} |
| fp_5140.siq | 4 | 77 | ok | not_tested | partial {'playable': 71, 'unsupported': 6} |
| fp_5141.siq | 4 | 82 | ok | not_tested | partial {'playable': 70, 'unsupported': 6, 'invalid': 6} |
| fp_5614.siq | 4 | 90 | ok | not_tested | partial {'playable': 87, 'unsupported': 2, 'invalid': 1} |
| fp_5994.siq | 4 | 76 | ok | not_tested | partial {'playable': 69, 'unsupported': 6, 'invalid': 1} |
| fp_6040.siq | 4 | 101 | ok | not_tested | partial {'playable': 96, 'invalid': 1, 'unsupported': 4} |
| fp_6194.siq | 4 | 40 | ok | not_tested | playable {'playable': 40} |
| fp_6195.siq | 4 | 40 | ok | not_tested | partial {'playable': 38, 'unsupported': 2} |
| fp_6781.siq | 4 | 96 | ok | not_tested | playable {'playable': 96} |
| fp_6909.siq | 4 | 75 | ok | not_tested | playable {'playable': 75} |
| fp_6911.siq | 4 | 75 | ok | not_tested | playable {'playable': 75} |
| fp_6955.siq | 4 | 97 | ok | not_tested | partial {'unsupported': 11, 'playable': 85, 'invalid': 1} |
| fp_7011.siq | 4 | 30 | ok | not_tested | partial {'playable': 29, 'unsupported': 1} |
| fp_7098.siq | 4 | 80 | ok | not_tested | partial {'playable': 75, 'unsupported': 4, 'invalid': 1} |
| fp_7189.siq | 4 | 91 | ok | not_tested | partial {'playable': 88, 'invalid': 3} |
| fp_7240.siq | 4 | 111 | ok | not_tested | playable {'playable': 111} |
| fp_7364.siq | 4 | 0 | import_error:SiqV2ImportError:('duplicate_entry', '') | not_tested |  {} |
| fp_7960.siq | 4 | 97 | ok | not_tested | partial {'playable': 93, 'invalid': 4} |
| fp_8017.siq | 4 | 204 | ok | not_tested | partial {'playable': 194, 'unsupported': 10} |
| fp_8076.siq | 4 | 92 | ok | not_tested | partial {'playable': 82, 'unsupported': 10} |
| fp_8365.siq | 4 | 180 | ok | not_tested | partial {'playable': 161, 'unsupported': 19} |
| fp_8585.siq | 4 | 109 | ok | not_tested | partial {'playable': 82, 'unsupported': 27} |
| fp_8616.siq | 4 | 99 | ok | not_tested | partial {'playable': 85, 'unsupported': 14} |
| fp_8645.siq | 4 | 145 | ok | not_tested | partial {'playable': 96, 'unsupported': 49} |
| fp_8776.siq | 4 | 120 | ok | not_tested | partial {'playable': 101, 'unsupported': 19} |
| fp_8823.siq | 4 | 127 | ok | not_tested | partial {'playable': 109, 'unsupported': 18} |
| fp_8900.siq | 4 | 85 | ok | not_tested | partial {'unsupported': 21, 'playable': 59, 'invalid': 5} |
| fp_8957.siq | 4 | 98 | ok | not_tested | partial {'playable': 89, 'unsupported': 8, 'invalid': 1} |
| fp_8999.siq | 4 | 45 | ok | not_tested | playable {'playable': 45} |
| fp_9345.siq | 4 | 75 | ok | not_tested | partial {'playable': 73, 'invalid': 1, 'unsupported': 1} |
| fp_9376.siq | 4 | 187 | ok | not_tested | playable {'playable': 187} |
| fp_9514.siq | 4 | 187 | ok | not_tested | partial {'playable': 155, 'invalid': 2, 'unsupported': 30} |
| fp_9605.siq | 4 | 178 | ok | not_tested | playable {'playable': 178} |
| fp_9872.siq | 4 | 97 | ok | not_tested | partial {'playable': 89, 'unsupported': 7, 'invalid': 1} |
| fp_9887.siq | 4 | 164 | ok | not_tested | partial {'playable': 157, 'unsupported': 7} |
| local_Khoroshy_Pak_Ne_Pizdi.siq | 4 | 256 | ok | not_tested | playable {'playable': 256} |
| sib_10220.siq | 4 | 120 | ok | not_tested | partial {'playable': 111, 'unsupported': 8, 'invalid': 1} |
| sib_10241.siq | 4 | 82 | ok | not_tested | partial {'playable': 75, 'unsupported': 7} |
| sib_10253.siq | 4 | 93 | ok | not_tested | partial {'playable': 76, 'unsupported': 16, 'invalid': 1} |
| sib_10256.siq | 4 | 91 | ok | not_tested | partial {'playable': 90, 'unsupported': 1} |
| sib_10260.siq | 4 | 92 | ok | not_tested | partial {'playable': 90, 'unsupported': 2} |
| sib_10269.siq | 4 | 102 | ok | not_tested | partial {'playable': 97, 'invalid': 1, 'unsupported': 4} |
| sib_10272.siq | 4 | 95 | ok | not_tested | playable {'playable': 95} |
| sib_10277.siq | 4 | 109 | ok | not_tested | partial {'playable': 92, 'unsupported': 17} |
| sib_10330.siq | 4 | 54 | ok | not_tested | partial {'playable': 39, 'unsupported': 15} |
| sib_10333.siq | 4 | 105 | ok | not_tested | partial {'playable': 87, 'unsupported': 18} |
| sib_10340.siq | 4 | 99 | ok | not_tested | partial {'playable': 83, 'unsupported': 16} |
| sib_10350.siq | 4 | 96 | ok | not_tested | partial {'invalid': 17, 'playable': 61, 'unsupported': 18} |
| sib_10353.siq | 4 | 97 | ok | not_tested | partial {'playable': 64, 'unsupported': 21, 'invalid': 12} |
| sib_10354.siq | 4 | 97 | ok | not_tested | partial {'invalid': 38, 'unsupported': 22, 'playable': 37} |
| sib_10495.siq | 4 | 113 | ok | not_tested | partial {'unsupported': 25, 'playable': 87, 'invalid': 1} |
| sib_10496.siq | 4 | 97 | ok | not_tested | partial {'playable': 93, 'unsupported': 4} |
| sib_10560.siq | 4 | 94 | ok | not_tested | partial {'playable': 88, 'unsupported': 6} |
| sib_10612.siq | 4 | 97 | ok | not_tested | playable {'playable': 97} |
| sib_10646.siq | 4 | 98 | ok | not_tested | partial {'playable': 73, 'unsupported': 15, 'invalid': 10} |
| sib_10651.siq | 4 | 97 | ok | not_tested | partial {'playable': 81, 'unsupported': 16} |
| sib_10669.siq | 4 | 95 | ok | not_tested | partial {'playable': 80, 'unsupported': 15} |
| sib_10677.siq | 4 | 93 | ok | not_tested | partial {'unsupported': 16, 'playable': 77} |
| sib_10726.siq | 4 | 97 | ok | not_tested | partial {'playable': 88, 'unsupported': 9} |
| sib_10762.siq | 4 | 93 | ok | not_tested | partial {'playable': 74, 'unsupported': 18, 'invalid': 1} |
| sib_10871.siq | 4 | 82 | ok | not_tested | partial {'playable': 77, 'unsupported': 5} |
| sib_10875.siq | 4 | 95 | ok | not_tested | partial {'playable': 90, 'unsupported': 4, 'invalid': 1} |
| sib_10876.siq | 4 | 95 | ok | not_tested | partial {'playable': 84, 'unsupported': 11} |
| sib_10888.siq | 4 | 95 | ok | not_tested | partial {'playable': 91, 'unsupported': 4} |
| sib_10911.siq | 4 | 85 | ok | not_tested | playable {'playable': 85} |
| sib_10917.siq | 4 | 120 | ok | not_tested | partial {'unsupported': 8, 'playable': 112} |
| sib_23320.siq | 5 | 82 | ok | not_tested | partial {'unsupported': 10, 'playable': 71, 'invalid': 1} |
| sib_23321.siq | 5 | 97 | ok | not_tested | playable {'playable': 97} |
| sib_23322.siq | 5 | 112 | ok | not_tested | playable {'playable': 112} |
| sib_23323.siq | 5 | 123 | ok | not_tested | partial {'playable': 118, 'unsupported': 5} |
| sib_23326.siq | 5 | 83 | ok | not_tested | partial {'playable': 68, 'unsupported': 14, 'invalid': 1} |
| sib_23328.siq | 5 | 327 | ok | not_tested | partial {'playable': 319, 'unsupported': 8} |
| sib_23329.siq | 5 | 82 | ok | not_tested | partial {'playable': 62, 'unsupported': 18, 'invalid': 2} |
| sib_23330.siq | 5 | 104 | ok | not_tested | partial {'playable': 100, 'unsupported': 3, 'invalid': 1} |
| sib_23333.siq | 5 | 76 | ok | not_tested | partial {'playable': 64, 'unsupported': 12} |
| sib_23334.siq | 5 | 160 | ok | not_tested | playable {'playable': 160} |
| sib_23335.siq | 5 | 146 | ok | not_tested | partial {'playable': 139, 'unsupported': 7} |
| sib_23336.siq | 5 | 111 | ok | not_tested | playable {'playable': 111} |
| sib_23340.siq | 5 | 128 | ok | not_tested | partial {'playable': 116, 'unsupported': 12} |
| sib_23342.siq | 5 | 86 | ok | not_tested | partial {'playable': 80, 'invalid': 1, 'unsupported': 5} |
| sib_23343.siq | 5 | 0 | import_error:SiqV2ImportError:('duplicate_entry', '') | not_tested |  {} |
| sib_23344.siq | 5 | 329 | ok | not_tested | partial {'playable': 303, 'unsupported': 25, 'invalid': 1} |
| sib_23346.siq | 5 | 106 | ok | not_tested | partial {'playable': 97, 'invalid': 4, 'unsupported': 5} |
| sib_23347.siq | 5 | 80 | ok | not_tested | partial {'playable': 79, 'unsupported': 1} |
| sib_23348.siq | 5 | 226 | ok | not_tested | partial {'playable': 206, 'unsupported': 9, 'invalid': 11} |
| sib_23349.siq | 5 | 83 | ok | not_tested | partial {'playable': 68, 'unsupported': 14, 'invalid': 1} |
| sib_23351.siq | 5 | 148 | ok | not_tested | partial {'playable': 145, 'unsupported': 3} |
| sib_23352.siq | 5 | 115 | ok | not_tested | partial {'playable': 104, 'unsupported': 11} |
| sib_23353.siq | 5 | 152 | ok | not_tested | partial {'playable': 148, 'unsupported': 3, 'invalid': 1} |
| sib_23354.siq | 5 | 90 | ok | not_tested | partial {'playable': 89, 'invalid': 1} |
| sib_23356.siq | 5 | 87 | ok | not_tested | playable {'playable': 87} |
| sib_23357.siq | 5 | 151 | ok | not_tested | partial {'playable': 126, 'unsupported': 25} |
| sib_23362.siq | 4 | 95 | ok | not_tested | partial {'playable': 84, 'unsupported': 11} |
| sib_23363.siq | 5 | 139 | ok | not_tested | partial {'playable': 124, 'unsupported': 15} |
| sib_23365.siq | 5 | 27 | ok | not_tested | blocked {'unsupported': 27} |
| sib_23366.siq | 5 | 0 | import_error:SiqV2ImportError:('duplicate_entry', '') | not_tested |  {} |
| sib_23367.siq | 5 | 175 | ok | not_tested | partial {'playable': 148, 'unsupported': 25, 'invalid': 2} |
| sib_23368.siq | 5 | 150 | ok | not_tested | partial {'playable': 134, 'unsupported': 15, 'invalid': 1} |
| sib_23371.siq | 5 | 176 | ok | not_tested | partial {'playable': 172, 'unsupported': 4} |
| sib_23372.siq | 5 | 82 | ok | not_tested | partial {'playable': 67, 'unsupported': 15} |
| sib_23373.siq | 5 | 225 | ok | not_tested | partial {'playable': 224, 'unsupported': 1} |
| sib_23374.siq | 5 | 88 | ok | not_tested | partial {'playable': 78, 'unsupported': 10} |
| sib_26046.siq | 5 | 114 | ok | not_tested | partial {'playable': 104, 'unsupported': 10} |
| sib_26047.siq | 5 | 98 | ok | not_tested | partial {'playable': 75, 'unsupported': 23} |
| sib_26049.siq | 5 | 126 | ok | not_tested | partial {'playable': 114, 'unsupported': 12} |
| sib_26050.siq | 5 | 192 | ok | not_tested | partial {'playable': 174, 'invalid': 10, 'unsupported': 8} |
| sib_26052.siq | 5 | 186 | ok | not_tested | partial {'playable': 177, 'unsupported': 9} |
| sib_26053.siq | 5 | 94 | ok | not_tested | partial {'playable': 89, 'unsupported': 5} |
| sib_26054.siq | 5 | 175 | ok | not_tested | partial {'playable': 162, 'invalid': 4, 'unsupported': 9} |
| sib_26055.siq | 5 | 199 | ok | not_tested | partial {'playable': 184, 'unsupported': 14, 'invalid': 1} |
| sib_26060.siq | 5 | 168 | ok | not_tested | partial {'unsupported': 33, 'playable': 133, 'invalid': 2} |
| sib_26062.siq | 5 | 80 | ok | not_tested | partial {'playable': 71, 'unsupported': 4, 'invalid': 5} |
| sib_26063.siq | 5 | 98 | ok | not_tested | partial {'playable': 91, 'unsupported': 7} |
| sib_26064.siq | 5 | 90 | ok | not_tested | partial {'playable': 86, 'unsupported': 4} |
| sib_26066.siq | 5 | 97 | ok | not_tested | partial {'playable': 89, 'unsupported': 8} |
| sib_26068.siq | 5 | 120 | ok | not_tested | partial {'playable': 84, 'unsupported': 36} |
| sib_26069.siq | 5 | 95 | ok | not_tested | partial {'playable': 93, 'invalid': 1, 'unsupported': 1} |
| sib_26070.siq | 5 | 90 | ok | not_tested | partial {'playable': 84, 'unsupported': 6} |
| sib_26072.siq | 5 | 133 | ok | not_tested | partial {'playable': 104, 'unsupported': 28, 'invalid': 1} |
| sib_26073.siq | 5 | 195 | ok | not_tested | partial {'playable': 179, 'invalid': 2, 'unsupported': 14} |
| sib_26074.siq | 5 | 275 | ok | not_tested | playable {'playable': 275} |
| sib_26075.siq | 5 | 120 | ok | not_tested | partial {'playable': 115, 'unsupported': 5} |
| sib_26079.siq | 5 | 95 | ok | not_tested | partial {'playable': 90, 'unsupported': 5} |
| sib_26080.siq | 5 | 156 | ok | not_tested | partial {'playable': 132, 'unsupported': 24} |
| sib_26081.siq | 5 | 97 | ok | not_tested | partial {'playable': 89, 'unsupported': 8} |
| sib_26082.siq | 5 | 110 | ok | not_tested | playable {'playable': 110} |
| sib_26084.siq | 5 | 96 | ok | not_tested | partial {'playable': 85, 'unsupported': 11} |
| sib_26085.siq | 5 | 172 | ok | not_tested | partial {'playable': 171, 'unsupported': 1} |
| sib_26086.siq | 5 | 97 | ok | not_tested | partial {'playable': 93, 'unsupported': 4} |
| sib_26087.siq | 5 | 126 | ok | not_tested | partial {'playable': 94, 'unsupported': 32} |
| sib_26090.siq | 5 | 131 | ok | not_tested | partial {'playable': 108, 'unsupported': 22, 'invalid': 1} |
| sib_26091.siq | 5 | 152 | ok | not_tested | partial {'playable': 135, 'unsupported': 17} |
| sib_26092.siq | 5 | 156 | ok | not_tested | playable {'playable': 156} |
| sib_26093.siq | 5 | 112 | ok | not_tested | partial {'playable': 110, 'invalid': 2} |
