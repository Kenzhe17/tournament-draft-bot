# Quiz Time V2 — Real SIQ Corpus Audit

Corpus: `C:\Users\2006k\Downloads\qt2-corpus` | packs: 194 | imported: 176 | questions: 21892 | ffmpeg: True

## Pack counts by SIQ version

| version | packs |
|---|---|
| 4 | 109 |
| 5 | 67 |

## Question status counts

| status | count | % of total |
|---|---|---|
| playable | 18466 | 84.4% (denominator 21892) |
| unsupported | 2744 | 12.5% (denominator 21892) |
| invalid | 682 | 3.1% (denominator 21892) |

## Primary reason frequency

| reason | count |
|---|---|
| `unsupported_mechanic` | 1732 |
| `invalid_question` | 682 |
| `answer_kind_not_playable` | 176 |
| `unsupported_answer_kind` | 20 |
| `unsupported_media_kind` | 7 |
| `asset_not_ready:004515ea-a259-4e3d-96c8-3987faed149d#11/media/1` | 3 |
| `asset_not_ready:004515ea-a259-4e3d-96c8-3987faed149d#16/media/1` | 3 |
| `asset_not_ready:004515ea-a259-4e3d-96c8-3987faed149d#47/media/1` | 3 |
| `asset_not_ready:004515ea-a259-4e3d-96c8-3987faed149d#48/media/1` | 3 |
| `asset_not_ready:004515ea-a259-4e3d-96c8-3987faed149d#49/media/1` | 3 |
| `asset_not_ready:004515ea-a259-4e3d-96c8-3987faed149d#91/media/1` | 3 |
| `asset_not_ready:004515ea-a259-4e3d-96c8-3987faed149d#92/media/1` | 3 |
| `asset_not_ready:004515ea-a259-4e3d-96c8-3987faed149d#93/media/1` | 3 |
| `asset_not_ready:004515ea-a259-4e3d-96c8-3987faed149d#94/media/1` | 3 |
| `asset_not_ready:004515ea-a259-4e3d-96c8-3987faed149d#95/media/1` | 3 |
| `asset_not_ready:58759a8d-cf18-4109-9474-02c60308a073#59/media/1` | 2 |
| `asset_not_ready:004515ea-a259-4e3d-96c8-3987faed149d#73/media/1` | 2 |
| `asset_not_ready:004515ea-a259-4e3d-96c8-3987faed149d#76/media/1` | 2 |
| `asset_not_ready:004515ea-a259-4e3d-96c8-3987faed149d#81/media/1` | 2 |
| `asset_not_ready:004515ea-a259-4e3d-96c8-3987faed149d#90/media/1` | 2 |
| `asset_not_ready:e483411e-a343-4b46-b219-060650939a25#5/media/1` | 2 |
| `asset_not_ready:e483411e-a343-4b46-b219-060650939a25#9/media/1` | 2 |
| `asset_not_ready:e483411e-a343-4b46-b219-060650939a25#10/media/1` | 2 |
| `asset_not_ready:e483411e-a343-4b46-b219-060650939a25#14/media/1` | 2 |
| `asset_not_ready:e483411e-a343-4b46-b219-060650939a25#41/media/1` | 2 |
| `asset_not_ready:38af6d1f-6eed-4a13-8d8f-1feda156f3c4#39/media/1` | 2 |
| `asset_not_ready:38af6d1f-6eed-4a13-8d8f-1feda156f3c4#51/media/1` | 2 |
| `asset_not_ready:38af6d1f-6eed-4a13-8d8f-1feda156f3c4#69/media/1` | 2 |
| `asset_not_ready:38af6d1f-6eed-4a13-8d8f-1feda156f3c4#71/media/1` | 2 |
| `asset_not_ready:38af6d1f-6eed-4a13-8d8f-1feda156f3c4#74/media/1` | 2 |

## Loss by pipeline stage

| stage | count |
|---|---|
| structural | 2617 |
| media | 809 |

## Media kinds / mechanisms / answer kinds

- media: `{'image': 12219, 'text': 21892, 'audio': 3467, 'video': 1112, 'html': 8}`
- mechanisms: `{'simple': 19963, 'cat': 491, 'auction': 363, 'secret': 249, 'bagcat': 216, 'sponsored': 202, 'answer_type:select': 200, 'stake': 66, 'norisk': 45, 'forall': 38, 'answer_type:point': 27, 'secretpublicprice': 14, 'stakeall': 14, 'игры': 1, 'аниме': 1}`
- answer kinds: `{'aliases': 21692, 'choice': 200}`

## Pack detail

| file | ver | q | import | prepare | admission |
|---|---|---|---|---|---|
| fp_10052.siq | 4 | 89 | ok | ok | partial {'playable': 75, 'unsupported': 14} |
| fp_10189.siq | 4 | 97 | ok | ok | playable {'playable': 97} |
| fp_10508.siq | 4 | 132 | ok | ok | partial {'invalid': 93, 'unsupported': 11, 'playable': 28} |
| fp_10640.siq | 4 | 0 | import_error:AttributeError:'NoneType' object has no attribute 'text' | not_tested |  {} |
| fp_10676.siq | 4 | 207 | ok | ok | partial {'playable': 171, 'unsupported': 36} |
| fp_10677.siq | 4 | 185 | ok | ok | partial {'playable': 164, 'unsupported': 21} |
| fp_10865.siq | 4 | 97 | ok | ok | partial {'playable': 84, 'unsupported': 12, 'invalid': 1} |
| fp_10973.siq | 4 | 0 | import_error:AttributeError:'NoneType' object has no attribute 'text' | not_tested |  {} |
| fp_11063.siq | 4 | 0 | import_error:AttributeError:'NoneType' object has no attribute 'text' | not_tested |  {} |
| fp_11135.siq | 4 | 27 | ok | ok | blocked {'unsupported': 27} |
| fp_11213.siq | 4 | 147 | ok | ok | partial {'playable': 98, 'unsupported': 49} |
| fp_11408.siq | 4 | 152 | ok | ok | partial {'invalid': 2, 'playable': 127, 'unsupported': 23} |
| fp_11464.siq | 4 | 86 | ok | ok | partial {'playable': 82, 'invalid': 3, 'unsupported': 1} |
| fp_11465.siq | 4 | 71 | ok | ok | partial {'playable': 70, 'invalid': 1} |
| fp_11762.siq | 4 | 0 | import_error:SiqV2ImportError:('duplicate_entry', '') | not_tested |  {} |
| fp_11821.siq | 4 | 91 | ok | ok | partial {'playable': 78, 'unsupported': 13} |
| fp_11824.siq | 4 | 0 | import_error:AttributeError:'NoneType' object has no attribute 'text' | not_tested |  {} |
| fp_11826.siq | 4 | 90 | ok | ok | partial {'playable': 73, 'unsupported': 16, 'invalid': 1} |
| fp_11828.siq | 4 | 175 | ok | ok | partial {'playable': 152, 'unsupported': 23} |
| fp_11951.siq | 4 | 0 | import_error:SiqV2ImportError:('duplicate_entry', '') | not_tested |  {} |
| fp_12153.siq | 4 | 144 | ok | ok | partial {'playable': 120, 'unsupported': 15, 'invalid': 9} |
| fp_12308.siq | 4 | 95 | ok | ok | partial {'playable': 91, 'unsupported': 2, 'invalid': 2} |
| fp_12669.siq | 4 | 350 | ok | ok | partial {'playable': 305, 'unsupported': 45} |
| fp_12775.siq | 4 | 136 | ok | ok | partial {'playable': 133, 'unsupported': 3} |
| fp_12783.siq | 4 | 366 | ok | ok | partial {'playable': 320, 'unsupported': 45, 'invalid': 1} |
| fp_12834.siq | 4 | 369 | ok | ok | partial {'playable': 326, 'unsupported': 43} |
| fp_12846.siq | 4 | 186 | ok | ok | blocked {'invalid': 185, 'unsupported': 1} |
| fp_12876.siq | 4 | 97 | ok | ok | partial {'playable': 71, 'unsupported': 26} |
| fp_12914.siq | 4 | 103 | ok | ok | partial {'playable': 65, 'unsupported': 36, 'invalid': 2} |
| fp_12922.siq | 4 | 0 | import_error:SiqV2ImportError:('duplicate_entry', '') | not_tested |  {} |
| fp_12924.siq | 4 | 82 | ok | ok | partial {'playable': 65, 'unsupported': 16, 'invalid': 1} |
| fp_13003.siq | 4 | 180 | ok | ok | partial {'playable': 165, 'unsupported': 15} |
| fp_13181.siq | 4 | 0 | import_error:AttributeError:'NoneType' object has no attribute 'text' | not_tested |  {} |
| fp_13280.siq | 4 | 97 | ok | ok | partial {'unsupported': 29, 'playable': 67, 'invalid': 1} |
| fp_13329.siq | 4 | 341 | ok | ok | partial {'unsupported': 101, 'playable': 240} |
| fp_13351.siq | 4 | 192 | ok | ok | partial {'playable': 177, 'unsupported': 12, 'invalid': 3} |
| fp_13358.siq | 4 | 199 | ok | ok | partial {'playable': 184, 'invalid': 3, 'unsupported': 12} |
| fp_13363.siq | 4 | 194 | ok | ok | partial {'playable': 177, 'unsupported': 17} |
| fp_13364.siq | 4 | 170 | ok | ok | partial {'unsupported': 16, 'playable': 154} |
| fp_13388.siq | 4 | 201 | ok | ok | partial {'playable': 183, 'invalid': 2, 'unsupported': 16} |
| fp_13416.siq | 4 | 203 | ok | ok | partial {'playable': 195, 'unsupported': 8} |
| fp_27258.siq | None | 0 | no_version | not_tested |  {} |
| fp_27260.siq | None | 0 | no_version | not_tested |  {} |
| fp_27261.siq | 5 | 90 | ok | ok | partial {'playable': 86, 'unsupported': 4} |
| fp_27326.siq | None | 0 | no_version | not_tested |  {} |
| fp_27327.siq | None | 0 | no_version | not_tested |  {} |
| fp_27350.siq | 5 | 90 | ok | ok | partial {'playable': 76, 'unsupported': 14} |
| fp_27358.siq | 5 | 95 | ok | ok | partial {'playable': 88, 'unsupported': 7} |
| fp_3328.siq | 4 | 105 | ok | ok | partial {'playable': 87, 'unsupported': 18} |
| fp_3330.siq | 4 | 108 | ok | ok | partial {'playable': 93, 'unsupported': 15} |
| fp_3334.siq | 4 | 108 | ok | ok | partial {'playable': 97, 'unsupported': 11} |
| fp_3360.siq | 4 | 109 | ok | ok | partial {'playable': 78, 'unsupported': 31} |
| fp_3393.siq | 4 | 54 | ok | ok | partial {'playable': 34, 'unsupported': 20} |
| fp_3666.siq | 4 | 111 | ok | ok | partial {'playable': 79, 'unsupported': 31, 'invalid': 1} |
| fp_3751.siq | 4 | 75 | ok | ok | playable {'playable': 75} |
| fp_3757.siq | 4 | 75 | ok | ok | playable {'playable': 75} |
| fp_4150.siq | 4 | 69 | ok | ok | partial {'playable': 59, 'invalid': 2, 'unsupported': 8} |
| fp_4640.siq | 3 | 0 | unsupported_version | not_tested |  {} |
| fp_4673.siq | 4 | 60 | ok | ok | partial {'playable': 36, 'unsupported': 20, 'invalid': 4} |
| fp_4688.siq | 4 | 91 | ok | ok | partial {'playable': 87, 'unsupported': 2, 'invalid': 2} |
| fp_5002.siq | 4 | 195 | ok | ok | partial {'playable': 154, 'unsupported': 32, 'invalid': 9} |
| fp_5140.siq | 4 | 77 | ok | ok | partial {'playable': 63, 'unsupported': 14} |
| fp_5141.siq | 4 | 0 | import_error:AttributeError:'NoneType' object has no attribute 'text' | not_tested |  {} |
| fp_5614.siq | 4 | 90 | ok | ok | partial {'playable': 82, 'unsupported': 7, 'invalid': 1} |
| fp_5994.siq | 4 | 76 | ok | ok | partial {'playable': 62, 'unsupported': 13, 'invalid': 1} |
| fp_6040.siq | 4 | 101 | ok | ok | partial {'playable': 78, 'unsupported': 22, 'invalid': 1} |
| fp_6194.siq | 4 | 40 | ok | ok | partial {'unsupported': 5, 'playable': 35} |
| fp_6195.siq | 4 | 40 | ok | ok | partial {'playable': 35, 'unsupported': 5} |
| fp_6781.siq | 4 | 96 | ok | ok | playable {'playable': 96} |
| fp_6909.siq | 4 | 75 | ok | ok | partial {'playable': 72, 'unsupported': 3} |
| fp_6911.siq | 4 | 75 | ok | ok | partial {'playable': 72, 'unsupported': 3} |
| fp_6955.siq | 4 | 97 | ok | ok | partial {'unsupported': 20, 'playable': 76, 'invalid': 1} |
| fp_7011.siq | 4 | 30 | ok | ok | partial {'unsupported': 6, 'playable': 24} |
| fp_7098.siq | 4 | 80 | ok | ok | partial {'playable': 75, 'unsupported': 4, 'invalid': 1} |
| fp_7189.siq | 4 | 91 | ok | ok | partial {'playable': 87, 'invalid': 3, 'unsupported': 1} |
| fp_7240.siq | 4 | 111 | ok | ok | partial {'playable': 106, 'unsupported': 5} |
| fp_7364.siq | 4 | 0 | import_error:SiqV2ImportError:('duplicate_entry', '') | not_tested |  {} |
| fp_7960.siq | 4 | 97 | ok | ok | partial {'playable': 87, 'unsupported': 6, 'invalid': 4} |
| fp_8017.siq | 4 | 204 | ok | ok | partial {'playable': 191, 'unsupported': 13} |
| fp_8076.siq | 4 | 92 | ok | ok | partial {'playable': 76, 'unsupported': 16} |
| fp_8365.siq | 4 | 180 | ok | ok | partial {'playable': 161, 'unsupported': 19} |
| fp_8585.siq | 4 | 109 | ok | ok | partial {'playable': 76, 'unsupported': 33} |
| fp_8616.siq | 4 | 99 | ok | ok | partial {'playable': 76, 'invalid': 6, 'unsupported': 17} |
| fp_8645.siq | 4 | 145 | ok | ok | partial {'playable': 90, 'unsupported': 55} |
| fp_8776.siq | 4 | 120 | ok | ok | partial {'playable': 99, 'unsupported': 21} |
| fp_8823.siq | 4 | 127 | ok | ok | partial {'playable': 108, 'unsupported': 19} |
| fp_8900.siq | 4 | 85 | ok | ok | partial {'unsupported': 21, 'playable': 59, 'invalid': 5} |
| fp_8957.siq | 4 | 98 | ok | ok | partial {'playable': 80, 'unsupported': 17, 'invalid': 1} |
| fp_8999.siq | 4 | 45 | ok | ok | partial {'playable': 43, 'unsupported': 2} |
| fp_9345.siq | 4 | 75 | ok | ok | partial {'playable': 70, 'invalid': 1, 'unsupported': 4} |
| fp_9376.siq | 4 | 187 | ok | ok | partial {'playable': 175, 'unsupported': 12} |
| fp_9514.siq | 4 | 187 | ok | ok | partial {'playable': 148, 'unsupported': 37, 'invalid': 2} |
| fp_9605.siq | 4 | 178 | ok | ok | partial {'playable': 168, 'invalid': 1, 'unsupported': 9} |
| fp_9872.siq | 4 | 97 | ok | ok | partial {'playable': 82, 'unsupported': 14, 'invalid': 1} |
| fp_9887.siq | 4 | 164 | ok | ok | partial {'unsupported': 12, 'playable': 152} |
| local_Khoroshy_Pak_Ne_Pizdi.siq | 4 | 256 | ok | ok | partial {'playable': 255, 'unsupported': 1} |
| sib_10220.siq | 4 | 120 | ok | ok | partial {'playable': 108, 'unsupported': 11, 'invalid': 1} |
| sib_10241.siq | 4 | 82 | ok | ok | partial {'playable': 74, 'unsupported': 8} |
| sib_10253.siq | 4 | 93 | ok | ok | partial {'playable': 70, 'unsupported': 22, 'invalid': 1} |
| sib_10256.siq | 4 | 91 | ok | ok | partial {'playable': 72, 'unsupported': 19} |
| sib_10260.siq | 4 | 92 | ok | ok | partial {'playable': 59, 'unsupported': 33} |
| sib_10269.siq | 4 | 102 | ok | ok | partial {'unsupported': 16, 'playable': 85, 'invalid': 1} |
| sib_10272.siq | 4 | 95 | ok | ok | playable {'playable': 95} |
| sib_10277.siq | 4 | 109 | ok | ok | partial {'playable': 78, 'unsupported': 31} |
| sib_10330.siq | 4 | 54 | ok | ok | partial {'playable': 34, 'unsupported': 20} |
| sib_10333.siq | 4 | 105 | ok | ok | partial {'playable': 86, 'unsupported': 19} |
| sib_10340.siq | 4 | 99 | ok | ok | partial {'playable': 76, 'unsupported': 23} |
| sib_10350.siq | 4 | 96 | ok | ok | partial {'invalid': 17, 'playable': 61, 'unsupported': 18} |
| sib_10353.siq | 4 | 97 | ok | ok | partial {'playable': 64, 'unsupported': 21, 'invalid': 12} |
| sib_10354.siq | 4 | 97 | ok | ok | partial {'invalid': 38, 'unsupported': 22, 'playable': 37} |
| sib_10495.siq | 4 | 113 | ok | ok | partial {'unsupported': 26, 'playable': 86, 'invalid': 1} |
| sib_10496.siq | 4 | 97 | ok | ok | partial {'playable': 93, 'unsupported': 4} |
| sib_10560.siq | 4 | 94 | ok | ok | partial {'playable': 88, 'unsupported': 6} |
| sib_10612.siq | 4 | 97 | ok | ok | partial {'playable': 93, 'unsupported': 4} |
| sib_10646.siq | 4 | 98 | ok | ok | partial {'playable': 73, 'unsupported': 15, 'invalid': 10} |
| sib_10651.siq | 4 | 97 | ok | ok | partial {'unsupported': 30, 'playable': 67} |
| sib_10669.siq | 4 | 95 | ok | ok | partial {'playable': 80, 'unsupported': 15} |
| sib_10677.siq | 4 | 93 | ok | ok | partial {'unsupported': 22, 'playable': 71} |
| sib_10726.siq | 4 | 97 | ok | ok | partial {'playable': 85, 'unsupported': 12} |
| sib_10762.siq | 4 | 93 | ok | ok | partial {'playable': 68, 'unsupported': 24, 'invalid': 1} |
| sib_10871.siq | 4 | 82 | ok | ok | partial {'playable': 77, 'unsupported': 5} |
| sib_10875.siq | 4 | 95 | ok | ok | partial {'playable': 90, 'unsupported': 4, 'invalid': 1} |
| sib_10876.siq | 4 | 95 | ok | ok | partial {'playable': 79, 'unsupported': 16} |
| sib_10888.siq | 4 | 95 | ok | ok | partial {'playable': 91, 'unsupported': 4} |
| sib_10911.siq | 4 | 85 | ok | ok | partial {'playable': 84, 'unsupported': 1} |
| sib_10917.siq | 4 | 120 | ok | ok | partial {'unsupported': 8, 'playable': 112} |
| sib_23320.siq | 5 | 82 | ok | ok | partial {'unsupported': 14, 'playable': 67, 'invalid': 1} |
| sib_23321.siq | 5 | 97 | ok | ok | partial {'unsupported': 56, 'playable': 41} |
| sib_23322.siq | 5 | 112 | ok | ok | playable {'playable': 112} |
| sib_23323.siq | 5 | 123 | ok | ok | partial {'playable': 118, 'unsupported': 5} |
| sib_23326.siq | 5 | 83 | ok | ok | partial {'playable': 68, 'unsupported': 14, 'invalid': 1} |
| sib_23328.siq | 5 | 327 | ok | ok | partial {'playable': 319, 'unsupported': 8} |
| sib_23329.siq | 5 | 82 | ok | ok | partial {'unsupported': 21, 'playable': 59, 'invalid': 2} |
| sib_23330.siq | 5 | 104 | ok | ok | partial {'playable': 100, 'unsupported': 3, 'invalid': 1} |
| sib_23333.siq | 5 | 76 | ok | ok | partial {'playable': 61, 'unsupported': 15} |
| sib_23334.siq | 5 | 160 | ok | ok | playable {'playable': 160} |
| sib_23335.siq | 5 | 146 | ok | ok | blocked {'invalid': 139, 'unsupported': 7} |
| sib_23336.siq | 5 | 111 | ok | ok | partial {'playable': 110, 'unsupported': 1} |
| sib_23340.siq | 5 | 128 | ok | ok | partial {'playable': 107, 'unsupported': 21} |
| sib_23342.siq | 5 | 86 | ok | ok | partial {'playable': 77, 'invalid': 2, 'unsupported': 7} |
| sib_23343.siq | 5 | 0 | import_error:SiqV2ImportError:('duplicate_entry', '') | not_tested |  {} |
| sib_23344.siq | 5 | 329 | ok | ok | partial {'playable': 260, 'unsupported': 62, 'invalid': 7} |
| sib_23346.siq | 5 | 106 | ok | ok | partial {'playable': 88, 'unsupported': 12, 'invalid': 6} |
| sib_23347.siq | 5 | 80 | ok | ok | partial {'playable': 73, 'unsupported': 7} |
| sib_23348.siq | 5 | 226 | ok | ok | partial {'playable': 175, 'unsupported': 12, 'invalid': 39} |
| sib_23349.siq | 5 | 83 | ok | ok | partial {'playable': 65, 'unsupported': 17, 'invalid': 1} |
| sib_23351.siq | 5 | 148 | ok | ok | partial {'playable': 144, 'unsupported': 4} |
| sib_23352.siq | 5 | 115 | ok | ok | partial {'playable': 103, 'unsupported': 12} |
| sib_23353.siq | 5 | 152 | ok | ok | partial {'playable': 148, 'unsupported': 3, 'invalid': 1} |
| sib_23354.siq | 5 | 90 | ok | ok | partial {'playable': 89, 'invalid': 1} |
| sib_23356.siq | 5 | 87 | ok | ok | playable {'playable': 87} |
| sib_23357.siq | 5 | 151 | ok | ok | partial {'playable': 120, 'unsupported': 31} |
| sib_23362.siq | 4 | 95 | ok | ok | partial {'playable': 84, 'unsupported': 11} |
| sib_23363.siq | 5 | 139 | ok | ok | partial {'playable': 121, 'unsupported': 18} |
| sib_23365.siq | 5 | 27 | ok | ok | blocked {'unsupported': 27} |
| sib_23366.siq | 5 | 0 | import_error:SiqV2ImportError:('duplicate_entry', '') | not_tested |  {} |
| sib_23367.siq | 5 | 175 | ok | ok | partial {'playable': 147, 'unsupported': 26, 'invalid': 2} |
| sib_23368.siq | 5 | 150 | ok | ok | partial {'playable': 125, 'unsupported': 24, 'invalid': 1} |
| sib_23371.siq | 5 | 176 | ok | ok | partial {'playable': 169, 'unsupported': 7} |
| sib_23372.siq | 5 | 0 | import_error:AttributeError:'NoneType' object has no attribute 'text' | not_tested |  {} |
| sib_23373.siq | 5 | 225 | ok | ok | partial {'playable': 219, 'unsupported': 6} |
| sib_23374.siq | 5 | 88 | ok | ok | partial {'playable': 78, 'unsupported': 10} |
| sib_26046.siq | 5 | 114 | ok | ok | partial {'playable': 103, 'unsupported': 11} |
| sib_26047.siq | 5 | 98 | ok | ok | partial {'playable': 72, 'unsupported': 26} |
| sib_26049.siq | 5 | 126 | ok | ok | partial {'playable': 111, 'unsupported': 15} |
| sib_26050.siq | 5 | 192 | ok | ok | partial {'playable': 169, 'invalid': 10, 'unsupported': 13} |
| sib_26052.siq | 5 | 186 | ok | ok | partial {'playable': 174, 'unsupported': 12} |
| sib_26053.siq | 5 | 94 | ok | ok | partial {'playable': 87, 'unsupported': 7} |
| sib_26054.siq | 5 | 175 | ok | ok | partial {'playable': 143, 'invalid': 12, 'unsupported': 20} |
| sib_26055.siq | 5 | 199 | ok | ok | partial {'playable': 182, 'unsupported': 15, 'invalid': 2} |
| sib_26060.siq | 5 | 168 | ok | ok | partial {'unsupported': 36, 'playable': 130, 'invalid': 2} |
| sib_26062.siq | 5 | 80 | ok | ok | partial {'playable': 67, 'unsupported': 8, 'invalid': 5} |
| sib_26063.siq | 5 | 98 | ok | ok | partial {'playable': 89, 'unsupported': 9} |
| sib_26064.siq | 5 | 90 | ok | ok | partial {'playable': 83, 'unsupported': 7} |
| sib_26066.siq | 5 | 97 | ok | ok | partial {'playable': 88, 'unsupported': 9} |
| sib_26068.siq | 5 | 120 | ok | ok | partial {'unsupported': 39, 'playable': 81} |
| sib_26069.siq | 5 | 95 | ok | ok | partial {'unsupported': 6, 'playable': 88, 'invalid': 1} |
| sib_26070.siq | 5 | 90 | ok | ok | partial {'playable': 80, 'unsupported': 10} |
| sib_26072.siq | 5 | 133 | ok | ok | partial {'playable': 103, 'unsupported': 29, 'invalid': 1} |
| sib_26073.siq | 5 | 195 | ok | ok | partial {'playable': 175, 'invalid': 2, 'unsupported': 18} |
| sib_26074.siq | 5 | 275 | ok | ok | partial {'playable': 274, 'unsupported': 1} |
| sib_26075.siq | 5 | 120 | ok | ok | partial {'playable': 115, 'unsupported': 5} |
| sib_26079.siq | 5 | 95 | ok | ok | partial {'playable': 83, 'unsupported': 12} |
| sib_26080.siq | 5 | 156 | ok | ok | partial {'playable': 128, 'unsupported': 28} |
| sib_26081.siq | 5 | 97 | ok | ok | partial {'playable': 88, 'unsupported': 9} |
| sib_26082.siq | 5 | 110 | ok | ok | partial {'playable': 107, 'unsupported': 3} |
| sib_26084.siq | 5 | 96 | ok | ok | partial {'playable': 84, 'unsupported': 12} |
| sib_26085.siq | 5 | 172 | ok | ok | partial {'playable': 155, 'unsupported': 17} |
| sib_26086.siq | 5 | 97 | ok | ok | partial {'playable': 83, 'unsupported': 14} |
| sib_26087.siq | 5 | 126 | ok | ok | partial {'playable': 86, 'unsupported': 40} |
| sib_26090.siq | 5 | 131 | ok | ok | partial {'playable': 108, 'unsupported': 22, 'invalid': 1} |
| sib_26091.siq | 5 | 152 | ok | ok | partial {'playable': 134, 'unsupported': 18} |
| sib_26092.siq | 5 | 156 | ok | ok | playable {'playable': 156} |
| sib_26093.siq | 5 | 112 | ok | ok | partial {'playable': 110, 'invalid': 2} |
