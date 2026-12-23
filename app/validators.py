from tickets.models import Customer, Product, CustomerProduct


def match_customer(email: str | None):
    if not email:
        return {
            "matched": False,
            "reason": "Customer email missing"
        }

    customers = list(
        Customer.objects.using("tms")
        .filter(email__iexact=email)[:2]
    )

    if len(customers) != 1:
        return {
            "matched": False,
            "reason": "A unique customer could not be identified"
        }

    customer = customers[0]
    return {
        "matched": True,
        "customer_id": customer.customer_id,
        "name": customer.name,
        "email": customer.email,
        "company_name": customer.company_name,
    }


def match_product(
    customer_id: str | None,
    product_name: str | None,
    model: str | None
):
    if not customer_id:
        return {
            "matched": False,
            "reason": "Customer must be matched first"
        }

    if not product_name and not model:
        return {
            "matched": False,
            "reason": "Product not identified"
        }

    assigned_product_ids = (
        CustomerProduct.objects.using("tms")
        .filter(customer_id=customer_id)
        .values_list("product_id", flat=True)
    )

    products = Product.objects.using("tms").filter(
        product_id__in=assigned_product_ids
    )

    input_name = (product_name or "").strip().lower()
    input_model = (model or "").strip().lower()

    matches = []
    for product in products:
        db_name = (product.product_name or "").strip().lower()
        db_model = (product.model or "").strip().lower()

        # Reject conflicting product names or models.
        if input_name and input_name != db_name:
            continue

        if input_model and input_model != db_model:
            continue

        # At least one supplied identifier must match.
        if (
            (input_name and input_name == db_name)
            or (input_model and input_model == db_model)
        ):
            matches.append(product)
            if len(matches) > 1:
                return {"matched": False, "reason": "Multiple assigned products match"}
    if matches:
        item = matches[0]
        return {"matched": True, "product_id": item.product_id,
                "product_name": item.product_name, "model": item.model}

    return {
        "matched": False,
        "reason": "Product is not mapped to the customer"
    }
