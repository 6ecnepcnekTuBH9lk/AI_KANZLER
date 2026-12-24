from dataclasses import replace

from app.modules.product_matching.sources import code

from .adapters import key, obj
from .domain import currency, decimal

TYPES = {
    "Acquiring": "acquiring",
    "SaleCommission": "commission",
    "Logistic": "logistics",
    "LastMile": "logistics",
    "BackwardShipment": "logistics",
    "ReturnFlowLogistic": "logistics",
    "Shipment": "logistics",
    "SellerReturns": "logistics",
    "TemporaryPlacement": "storage",
    "ReturnStorageInTheWarehouse": "storage",
    "SupplyInbound": "acceptance",
    "Compensation": "compensations",
    "ItemCompensation": "compensations",
    "PayPerClick": "advertising",
    "Stencil": "advertising",
    "ExternalPromotion": "advertising",
    "InternetSiteAdvertising": "advertising",
    "BrandPromotion": "advertising",
    # The accrual-type dictionary returned by Ozon identifies these services separately.
    "CourierDeliveryReinvoice": "logistics_rebill",
    "CourierDeliveryReinvoiceReturn": "logistics_rebill",
    "CourierPickUpReinvoice": "logistics_rebill",
    "SellerReturnDelivery": "logistics",
    "LastMileCourier": "logistics",
    "LastMilePickUpPoint": "logistics",
    "PackageCost": "order_processing",
    "PackingFee": "order_processing",
    "ItemPacking": "order_processing",
    "ItemSealing": "order_processing",
    "Placements": "storage",
    "TemporaryPlacementsAgent": "storage",
    "VolumeWeightCharacteristicsProcessing": "order_processing",
    "CustomerReviews": "other_services",
    "Disposal": "other_services",
    "DisplayAdvertisingPlacement": "advertising",
    "PushCampaign": "advertising",
    "Promotion": "advertising",
    "PremiumMailingCommission": "other_services",
    "PenaltyFeeShipmentTimeExceeded": "penalties",
    "DefectFineErrors": "penalties",
    "DefectFineComplaint": "penalties",
    "DefectFineShipmentDelayRate": "penalties",
}


def leaves(row):
    """Use monetary leaf entries. Posting, delivery and accrual totals stay diagnostic."""
    category = row.get("accrued_category")
    if category == "POSTING":
        for product in obj(row.get("posting")).get("products") or ():
            sku = code(product.get("sku"))
            commission = obj(product.get("commission"))
            comm = commission.get("sale_commission")
            if comm is None:
                comm = commission.get("commission")
            if comm is not None:
                yield sku, "SaleCommission", comm
            for fee in obj(product.get("delivery")).get("services") or ():
                yield sku, code(fee.get("type_id")), fee.get("accrued")
    elif category == "ITEM":
        for item in obj(row.get("item_fees")).get("fees") or ():
            for fee in item.get("fees") or ():
                yield code(item.get("sku")), code(fee.get("type_id")), fee.get("accrued")
    elif category == "NON_ITEM" and (fee := obj(row.get("non_item_fee"))):
        yield "", code(fee.get("type_id")), fee.get("accrued")


def accrual_components(event, row, dictionary):
    for index, (sku, service, amount) in enumerate(leaves(row), 1):
        amount = obj(amount)
        raw = decimal(amount.get("amount"))
        metric = TYPES.get(dictionary.get(service, service), "unclassified_accrual")
        if raw is not None and metric not in {"compensations", "unclassified_accrual"}:
            raw = -raw
        yield replace(
            event,
            kind="report_component",
            key=key(event.key, index),
            amount=raw,
            currency=currency(amount.get("currency")),
            status=metric,
            identifiers=(("sku", sku), ("fbo_sku", sku), ("fbs_sku", sku)),
        )
