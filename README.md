# Topyou Parcel Tracker

Home Assistant integration for parcels sent with Topyou (Tongyou, 通邮, [track.szty56.com](https://track.szty56.com/#/)), a forwarder from Shenzhen. No account needed: a tracking code such as `TYZRB…YQ` is enough.

It uses the same entities, statuses and events as the [ha-parcel-integrations](https://ha-parcel-integrations.github.io/) family and is derived from [ha-sunyou](https://github.com/ha-parcel-integrations/ha-sunyou) (MIT). It is not an official part of that family.

## Installation

Copy `custom_components/topyou` into `config/custom_components/`, restart Home Assistant, then add **Topyou** under *Settings → Devices & services*. Add tracking codes under *Configure → Parcels*, or with the `topyou.track_parcel` action.

## Entities

| Entity | Meaning |
|---|---|
| `sensor.topyou_incoming_parcels` | Parcels under way, full list in `parcels` |
| `sensor.topyou_parcel_<code>` | One per parcel, the state is its status |
| `sensor.topyou_delivered_parcels` | Recently delivered parcels |
| `sensor.topyou_next_delivery`, `calendar.topyou_deliveries` | Empty: Topyou gives no delivery date |
| `sensor.topyou_en_route_to_pickup_point`, `sensor.topyou_awaiting_pickup` | Filled only when the courier's text names a pickup point |
| `sensor.topyou_last_successful_update` | Diagnostic |
| `button.topyou_refresh` | Poll now |

Parcels are polled about every two hours, not between midnight and 6 a.m., and not at all when nothing is under way.

## Status

| Topyou | Label on the tracking page | `status` |
|---|---|---|
| no data | 查询不到 | `unknown` |
| 0 | 预上网 | `registered` |
| 5, 10, 13, 15, 20, 25 | 头程入库, 头程出库, 转运, 运输途中, 到达目的国家, 清关 | `in_transit` |
| 30 | 已签收 | `delivered` |
| 35 | 投递异常 | `problem` |
| 40 | 退件 | `returning` |

After arrival Topyou passes on the courier's own texts under status 20. The newest one can make the parcel `out_for_delivery`, `at_pickup_point` or `problem`. A status code that is not listed falls back to the newest event that can be mapped.

Times: Topyou's own lines are in China time. Relayed courier scans are on a UTC clock, although they state +08:00.

`raw_status` holds the place and text of the latest event. `url` opens Topyou's tracking page with the code filled in; press search (搜索) there.

## Hand-off

**From a shop to Topyou.** Shops such as ha-amazon call `topyou.track_parcel` with `tracking_code` and `contents`, and `topyou.untrack_parcel` when a code is superseded.

**From Topyou to the national carrier.** Once the parcel has arrived in the destination country (Topyou status 20, 25 or 35) and Topyou names the courier's tracking code (`transferNo`), it goes to that integration's `track_parcel` action, with its contents. Topyou knows the code from the first scan in China on, but until the parcel lands the courier has nothing to show.

**Until the courier's first scan both list it.** Topyou still reports customs clearance while the courier only knows the order. So the parcel stays here until the courier's integration shows more than `registered`, but under the courier's `carrier` and `barcode`. The [Parcel Aggregator](https://github.com/ha-parcel-integrations/ha-parcel-aggregator) counts equal pairs once. With the courier's first scan the parcel leaves Topyou and `topyou_parcel_handed_off` fires with `new_carrier` and `new_tracking_code`.

- The carrier is taken from the host of `transferNoUrl`, else from a number format that only one carrier uses (DHL `00340434…`, UPS `1Z…`, Hermes `H…`, iMile `6` + date as MMDDYY + six digits) or from the country at the end of a postal number such as `LP123456789FR` (AT, BE, CH, DE, ES, FR, IT, NL, US), else from Topyou's `carrierCode`, if the number fits that carrier. When none is certain, the parcel stays here and the log says why.
- Known: DHL, DPD, GLS, Hermes, UPS, iMile, FedEx, PostNL, bpost, La Poste, Österreichische Post, Swiss Post, Poste Italiane, Correos, InPost, Evri, USPS.
- If the carrier refuses the code, for example because it does not know it yet, the parcel stays here and is offered again on every update.
- If the carrier's integration is missing, a repair notice names it. iMile needs the separate ha-imile; without it the parcel stays here without a notice, and `url` opens it on iMile's page.
- `topyou.untrack_parcel` for a parcel that was handed over is passed to the carrier as well. It takes either code.
- It can be switched off under *Configure → Settings*. Parcels already handed over are still seen through.

## Events

`topyou_parcel_registered`, `topyou_parcel_status_changed` (`old_status`, `new_status`), `topyou_parcel_delivered`, `topyou_parcel_handed_off`. Each carries the whole parcel and `device_id`. The first update after a start fires none of them, except the hand-off.

## What is confirmed

Seen on real parcels: the event format, the two clocks, the weight in kilograms, an iMile number without a carrier name, and customs events that arrive after the courier's first own scan. Not seen yet, and reported in the log the first time it matters:

- the texts "driver is out for delivery" and "delivery associate is out for delivery"
- whether the format of an iMile number is ever used by another courier

What `carrierCode` and `transferNoUrl` hold when Topyou fills them is not known either.

## Disclaimer

Independent project, not affiliated with Topyou. It uses the public, undocumented endpoint of Topyou's website, which can change at any time.

## License

[MIT](LICENSE)
